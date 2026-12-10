"""Adaptador Supabase para IRepositorioChamado (persiste nas tabelas do Analista de Dados)."""

import re
import threading
import unicodedata
from datetime import UTC, datetime
from typing import Any

from src.core.exceptions import ConflitoConcorrencia, ValidacaoDominio
from src.core.supabase_client import SupabaseClient
from src.modules.autenticacao.schemas import Perfil
from src.modules.chamados.domain.entities import (
    Avaliacao,
    Chamado,
    Comentario,
    Evidencia,
    ExibicaoChamado,
    Prioridade,
    RegistroAuditoria,
    StatusChamado,
)
from src.modules.chamados.interfaces import FiltroChamados

_STATUS_PARA_DB: dict[StatusChamado, str] = {
    StatusChamado.ABERTO: "aguardando_triagem",
    StatusChamado.ATRIBUIDO: "atribuido",
    StatusChamado.EM_ATENDIMENTO: "em_atendimento",
    StatusChamado.REENCAMINHADO: "reencaminhado",
    StatusChamado.RESOLVIDO: "resolvido",
    StatusChamado.FECHADO: "concluido",
    StatusChamado.CANCELADO: "cancelado",
    StatusChamado.REABERTO: "reaberto",
}
_DB_PARA_STATUS: dict[str, StatusChamado] = {v: k for k, v in _STATUS_PARA_DB.items()}

_PRIO_PARA_DB: dict[Prioridade, str] = {
    Prioridade.BAIXA: "baixa",
    Prioridade.MEDIA: "media",
    Prioridade.ALTA: "alta",
    Prioridade.CRITICA: "critica",
}
_DB_PARA_PRIO: dict[str, Prioridade] = {v: k for k, v in _PRIO_PARA_DB.items()}

_SELECT_LISTAGEM = (
    "*,"
    "ambiente:ambientes(codigo,nome,campus:campi(nome),andar:andares(bloco:blocos(nome,codigo))),"
    "categoria:categorias(nome),"
    "evidencias:chamado_evidencias(count)"
)
"""Listagem em uma só consulta (embeds PostgREST + agregado de evidências)."""

_PERFIL_PARA_PAPEL_DB: dict[Perfil, str] = {
    Perfil.SOLICITANTE: "solicitante",
    Perfil.EXECUTOR: "executor",
    Perfil.GESTOR: "gestor",
    Perfil.ADMIN: "admin",
}

_ACAO_PARA_TIPO_EVENTO: dict[str, str] = {
    "ABERTURA": "abertura",
    "ATRIBUICAO": "atribuicao_inicial",
    "OBSERVACAO_ATRIBUICAO": "comentario_interno",
    "REENCAMINHAMENTO": "reencaminhamento",
    "INICIO_ATENDIMENTO": "mudanca_situacao",
    "RESOLUCAO": "mudanca_situacao",
    "REABERTURA": "mudanca_situacao",
    "AJUSTE_PRIORIDADE": "mudanca_situacao",
    "FECHAMENTO_AUTOMATICO": "mudanca_situacao",
    "AVALIACAO_FECHAMENTO": "avaliacao",
    "CANCELAMENTO": "cancelamento",
    "EVIDENCIA": "evidencia_anexada",
    "COMENTARIO": "comentario_interno",
    "COMENTARIO_INTERNO": "comentario_interno",
}


def _slug_codigo(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9]+", "_", sem_acento).strip("_").upper()[:40] or "GERAL"


def _parse_dt(valor: str | None) -> datetime | None:
    if not valor:
        return None
    dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _atende(c: Chamado, f: FiltroChamados) -> bool:
    return (
        (f.status is None or c.status is f.status)
        and c.status not in f.status_excluidos
        and (f.prioridade is None or c.prioridade is f.prioridade)
        and (f.solicitante_id is None or c.solicitante_id == f.solicitante_id)
        and (f.executor_id is None or c.executor_id == f.executor_id)
        and (f.local_id is None or c.local_id == f.local_id)
        and (f.categoria_id is None or c.categoria_id == f.categoria_id)
        and (f.criado_de is None or c.criado_em >= f.criado_de)
        and (f.criado_ate is None or c.criado_em <= f.criado_ate)
    )


class SupabaseRepositorioChamado:
    """Cumpre IRepositorioChamado persistindo em `chamados`, `chamado_historico`, etc."""

    def __init__(self, client: SupabaseClient) -> None:
        self._client = client
        self._lock = threading.RLock()

    def _mapas_catalogo(self) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
        ambs = self._client.select("ambientes", {"select": "id,codigo"})
        cats = self._client.select("categorias", {"select": "id,nome"})
        amb_cod_to_uuid = {str(a["codigo"]).upper(): str(a["id"]) for a in ambs}
        amb_uuid_to_cod = {str(a["id"]): str(a["codigo"]).upper() for a in ambs}
        cat_cod_to_uuid = {_slug_codigo(str(c["nome"])): str(c["id"]) for c in cats}
        cat_uuid_to_cod = {str(c["id"]): _slug_codigo(str(c["nome"])) for c in cats}
        return amb_cod_to_uuid, amb_uuid_to_cod, cat_cod_to_uuid, cat_uuid_to_cod

    def _para_entidade(
        self,
        row: dict[str, Any],
        amb_uuid_to_cod: dict[str, str],
        cat_uuid_to_cod: dict[str, str],
        carregar_filhos: bool = False,
    ) -> Chamado:
        chamado_uuid = str(row["id"])
        protocolo = str(row["protocolo"])
        criado = _parse_dt(row.get("criado_em")) or datetime.now(UTC)
        atualizado = _parse_dt(row.get("atualizado_em")) or criado
        concluido = _parse_dt(row.get("concluido_em"))
        status = _DB_PARA_STATUS.get(str(row["status"]), StatusChamado.ABERTO)
        prioridade = _DB_PARA_PRIO.get(str(row["prioridade"]), Prioridade.MEDIA)
        nota = row.get("nota_avaliacao")
        avaliacao = (
            Avaliacao(int(nota), row.get("comentario_avaliacao"), concluido or atualizado)
            if nota is not None else None
        )
        comentarios: list[Comentario] = []
        evidencias: list[Evidencia] = []
        if carregar_filhos:
            for c_row in self._client.select(
                "chamado_comentarios_internos",
                {"select": "*", "chamado_id": f"eq.{chamado_uuid}", "order": "criado_em.asc"},
            ):
                comentarios.append(Comentario(
                    id=str(c_row["id"]),
                    autor_id=str(c_row["autor_id"]),
                    autor_perfil=Perfil.GESTOR,
                    texto=str(c_row["mensagem"]),
                    interno=True,
                    criado_em=_parse_dt(c_row.get("criado_em")) or criado,
                ))
            for e_row in self._client.select(
                "chamado_evidencias",
                {"select": "*", "chamado_id": f"eq.{chamado_uuid}", "order": "criado_em.asc"},
            ):
                evidencias.append(Evidencia(
                    id=str(e_row["id"]),
                    nome_arquivo=str(e_row["nome_arquivo"]),
                    content_type=str(e_row["tipo_mime"]),
                    tamanho_bytes=int(e_row["tamanho_bytes"]),
                    caminho=str(e_row["storage_path"]),
                    enviado_por=str(e_row["enviado_por_id"]),
                    enviado_em=_parse_dt(e_row.get("criado_em")) or criado,
                ))
        descricao = str(row["descricao"])
        return Chamado(
            protocolo=protocolo,
            descricao=descricao,
            solicitante_id=str(row["solicitante_id"]),
            local_id=amb_uuid_to_cod.get(str(row["ambiente_id"]), str(row["ambiente_id"])),
            categoria_id=cat_uuid_to_cod.get(str(row["categoria_id"]), str(row["categoria_id"])),
            equipamento=None,
            prioridade=prioridade,
            criado_em=criado,
            atualizado_em=atualizado,
            impacta_aulas=bool(row.get("impede_atividade_letiva", False)),
            status=status,
            setor_id=str(row["setor_id"]) if row.get("setor_id") else None,
            executor_id=str(row["executor_id"]) if row.get("executor_id") else None,
            atribuido_por_id=(
                str(row["atribuido_por_id"]) if row.get("atribuido_por_id") else None
            ),
            atribuido_em=_parse_dt(row.get("atribuido_em")),
            orientacao_interna=(
                str(row["orientacao_interna"]) if row.get("orientacao_interna") else None
            ),
            data_limite=_parse_dt(row.get("data_limite")),
            solucao_aplicada=(
                str(row["solucao_aplicada"]) if row.get("solucao_aplicada") else None
            ),
            motivo_cancelamento=(
                str(row["motivo_cancelamento"]) if row.get("motivo_cancelamento") else None
            ),
            comentarios=comentarios,
            evidencias=evidencias,
            avaliacao=avaliacao,
            resolvido_em=concluido if status is StatusChamado.RESOLVIDO else None,
            fechado_em=concluido if status is StatusChamado.FECHADO else None,
            reaberturas=0,
        )

    def salvar(self, chamado: Chamado, atualizado_em_esperado: datetime | None) -> None:
        with self._lock:
            existentes: list[dict[str, Any]] = []
            if atualizado_em_esperado is not None:
                existentes = self._client.select(
                    "chamados",
                    {"select": "id,protocolo,atualizado_em", "protocolo": f"eq.{chamado.protocolo}", "limit": "1"},
                )
                if not existentes:
                    raise ConflitoConcorrencia(
                        f"Chamado {chamado.protocolo} não encontrado para atualização."
                    )
            amb_map, _, cat_map, _ = self._mapas_catalogo()
            amb_uuid = amb_map.get(chamado.local_id.upper())
            cat_uuid = cat_map.get(chamado.categoria_id.upper())
            if amb_uuid is None or cat_uuid is None:
                raise ValidacaoDominio("Local ou categoria não encontrados no catálogo Supabase.")

            concluido_dt = chamado.fechado_em or chamado.resolvido_em
            payload: dict[str, Any] = {
                "solicitante_id": chamado.solicitante_id,
                "categoria_id": cat_uuid,
                "ambiente_id": amb_uuid,
                "descricao": chamado.descricao,
                "impede_atividade_letiva": chamado.impacta_aulas,
                "prioridade": _PRIO_PARA_DB[chamado.prioridade],
                "status": _STATUS_PARA_DB[chamado.status],
                "setor_id": chamado.setor_id,
                "executor_id": chamado.executor_id,
                "atribuido_por_id": chamado.atribuido_por_id,
                "atribuido_em": (
                    chamado.atribuido_em.isoformat() if chamado.atribuido_em else None
                ),
                "orientacao_interna": chamado.orientacao_interna,
                "data_limite": (
                    chamado.data_limite.isoformat() if chamado.data_limite else None
                ),
                "solucao_aplicada": chamado.solucao_aplicada,
                "motivo_cancelamento": chamado.motivo_cancelamento,
                "nota_avaliacao": chamado.avaliacao.nota if chamado.avaliacao else None,
                "comentario_avaliacao": chamado.avaliacao.comentario if chamado.avaliacao else None,
                "concluido_em": concluido_dt.isoformat() if concluido_dt is not None else None,
                "atualizado_em": chamado.atualizado_em.isoformat(),
            }

            if atualizado_em_esperado is None:
                # O protocolo oficial é gerado pelo trigger BEFORE INSERT do Postgres
                # a partir da sequência global; não enviar o placeholder em memória
                # evita colisão quando o servidor reinicia.
                payload["criado_em"] = chamado.criado_em.isoformat()
                inserido = self._client.insert("chamados", payload)
                chamado_uuid = str(inserido["id"])
                # Triggers BEFORE INSERT do Supabase definem protocolo e prioridade oficiais.
                if inserido.get("protocolo"):
                    chamado.protocolo = str(inserido["protocolo"])
                if inserido.get("prioridade"):
                    chamado.prioridade = _DB_PARA_PRIO.get(
                        str(inserido["prioridade"]), chamado.prioridade
                    )
                if inserido.get("atualizado_em"):
                    chamado.atualizado_em = _parse_dt(inserido["atualizado_em"]) or chamado.atualizado_em
            else:
                chamado_uuid = str(existentes[0]["id"])
                atual_db_raw = existentes[0].get("atualizado_em")
                atual_db = _parse_dt(atual_db_raw)
                if atual_db is not None and atual_db != atualizado_em_esperado:
                    raise ConflitoConcorrencia(
                        f"Chamado {chamado.protocolo} foi alterado por outra operação."
                    )
                filtros_update = {"id": f"eq.{chamado_uuid}"}
                if atual_db_raw:
                    # Concorrência otimista distribuída usando `atualizado_em` no Postgres.
                    filtros_update["atualizado_em"] = f"eq.{atual_db_raw}"
                atualizados = self._client.update("chamados", filtros_update, payload)
                if not atualizados:
                    raise ConflitoConcorrencia(
                        f"Chamado {chamado.protocolo} foi alterado concorrentemente."
                    )
                if atualizados[0].get("atualizado_em"):
                    chamado.atualizado_em = (
                        _parse_dt(atualizados[0]["atualizado_em"]) or chamado.atualizado_em
                    )

            # Sincroniza comentários internos e evidências recém-adicionados
            if chamado.comentarios:
                exist_c = {
                    str(x["id"]) for x in self._client.select(
                        "chamado_comentarios_internos",
                        {"select": "id", "chamado_id": f"eq.{chamado_uuid}"},
                    )
                }
                for com in chamado.comentarios:
                    if com.interno and com.id not in exist_c:
                        self._client.insert("chamado_comentarios_internos", {
                            "id": com.id,
                            "chamado_id": chamado_uuid,
                            "autor_id": com.autor_id,
                            "mensagem": com.texto,
                            "criado_em": com.criado_em.isoformat(),
                        })

            if chamado.evidencias:
                exist_e = {
                    str(x["id"]) for x in self._client.select(
                        "chamado_evidencias",
                        {"select": "id", "chamado_id": f"eq.{chamado_uuid}"},
                    )
                }
                for ev in chamado.evidencias:
                    if ev.id not in exist_e:
                        etapa = "abertura" if chamado.status is StatusChamado.ABERTO else "atendimento"
                        self._client.insert("chamado_evidencias", {
                            "id": ev.id,
                            "chamado_id": chamado_uuid,
                            "enviado_por_id": ev.enviado_por,
                            "nome_arquivo": ev.nome_arquivo,
                            "storage_path": ev.caminho,
                            "tipo_mime": ev.content_type,
                            "tamanho_bytes": ev.tamanho_bytes,
                            "etapa": etapa,
                            "criado_em": ev.enviado_em.isoformat(),
                        })

            # Concluído: remove atualização de _versoes
            return

    def obter(self, protocolo: str) -> Chamado | None:
        linhas = self._client.select(
            "chamados", {"select": "*", "protocolo": f"eq.{protocolo}", "limit": "1"}
        )
        if not linhas:
            return None
        _, amb_u2c, _, cat_u2c = self._mapas_catalogo()
        return self._para_entidade(linhas[0], amb_u2c, cat_u2c, carregar_filhos=True)

    def listar(self, filtro: FiltroChamados) -> list[Chamado]:
        """Uma única consulta ao PostgREST para a listagem.

        Usa os relacionamentos criados pelo Analista de Dados (`ambientes.campus_id → campi`,
        `ambientes.andar_id → andares → blocos`) e a contagem agregada de evidências,
        em vez de carregar o catálogo inteiro a cada chamada. Os filtros de escopo
        (solicitante/executor/status) são aplicados no banco.
        """
        params: dict[str, str] = {"select": _SELECT_LISTAGEM, "order": "criado_em.desc"}
        if filtro.solicitante_id is not None:
            params["solicitante_id"] = f"eq.{filtro.solicitante_id}"
        if filtro.executor_id is not None:
            params["executor_id"] = f"eq.{filtro.executor_id}"
        if filtro.status is not None:
            params["status"] = f"eq.{_STATUS_PARA_DB[filtro.status]}"
        if filtro.prioridade is not None:
            params["prioridade"] = f"eq.{_PRIO_PARA_DB[filtro.prioridade]}"
        linhas = self._client.select("chamados", params)
        todos = [self._linha_listagem(r) for r in linhas]
        return [c for c in todos if _atende(c, filtro)]

    def _linha_listagem(self, row: dict[str, Any]) -> Chamado:
        amb: dict[str, Any] = row["ambiente"] if isinstance(row.get("ambiente"), dict) else {}
        cat: dict[str, Any] = row["categoria"] if isinstance(row.get("categoria"), dict) else {}
        campus: dict[str, Any] = amb["campus"] if isinstance(amb.get("campus"), dict) else {}
        andar: dict[str, Any] = amb["andar"] if isinstance(amb.get("andar"), dict) else {}
        bloco: dict[str, Any] = andar["bloco"] if isinstance(andar.get("bloco"), dict) else {}
        evid = row.get("evidencias")
        qtd = (
            int(evid[0].get("count") or 0)
            if isinstance(evid, list) and evid and isinstance(evid[0], dict)
            else 0
        )
        amb_u2c = {str(row["ambiente_id"]): str(amb["codigo"]).upper()} if amb.get("codigo") else {}
        cat_u2c = {str(row["categoria_id"]): _slug_codigo(str(cat["nome"]))} if cat.get("nome") else {}
        chamado = self._para_entidade(row, amb_u2c, cat_u2c, carregar_filhos=False)
        chamado.exibicao = ExibicaoChamado(
            local_nome=str(amb["nome"]) if amb.get("nome") else None,
            campus=str(campus["nome"]) if campus.get("nome") else None,
            bloco=str(bloco.get("codigo") or bloco.get("nome")) if bloco else None,
            qtd_evidencias=qtd,
        )
        return chamado

    def registrar_auditoria(self, registro: RegistroAuditoria) -> None:
        linhas = self._client.select(
            "chamados",
            {"select": "id,solicitante_id", "protocolo": f"eq.{registro.protocolo}", "limit": "1"},
        )
        if not linhas:
            return
        chamado_uuid = str(linhas[0]["id"])
        autor_id = (
            str(linhas[0]["solicitante_id"])
            if registro.ator_id == "SISTEMA"
            else registro.ator_id
        )
        papel_db = (
            _PERFIL_PARA_PAPEL_DB.get(registro.ator_perfil, "gestor")
            if registro.ator_perfil is not None
            else ("gestor" if not registro.visivel_solicitante else "solicitante")
        )
        self._client.insert("chamado_historico", {
            "id": registro.id,
            "chamado_id": chamado_uuid,
            "autor_id": autor_id,
            "papel_no_momento": papel_db,
            "tipo_evento": _ACAO_PARA_TIPO_EVENTO.get(registro.acao, "mudanca_situacao"),
            "titulo_evento": registro.acao,
            "detalhe": registro.detalhe,
            "status_anterior": (
                _STATUS_PARA_DB[registro.status_anterior] if registro.status_anterior else None
            ),
            "status_novo": _STATUS_PARA_DB[registro.status_novo],
            "criado_em": registro.registrado_em.isoformat(),
        })

    def listar_auditoria(self, protocolo: str) -> tuple[RegistroAuditoria, ...]:
        linhas = self._client.select(
            "chamados", {"select": "id", "protocolo": f"eq.{protocolo}", "limit": "1"}
        )
        if not linhas:
            return ()
        chamado_uuid = str(linhas[0]["id"])
        eventos = self._client.select(
            "chamado_historico",
            {"select": "*", "chamado_id": f"eq.{chamado_uuid}", "order": "criado_em.asc"},
        )
        saida: list[RegistroAuditoria] = []
        for ev in eventos:
            acao = str(ev.get("titulo_evento") or ev.get("tipo_evento") or "EVENTO")
            visivel = ev.get("tipo_evento") != "comentario_interno"
            sa = ev.get("status_anterior")
            sn = ev.get("status_novo") or "aguardando_triagem"
            saida.append(RegistroAuditoria(
                id=str(ev["id"]),
                protocolo=protocolo,
                ator_id=str(ev["autor_id"]),
                acao=acao,
                status_anterior=_DB_PARA_STATUS.get(str(sa)) if sa else None,
                status_novo=_DB_PARA_STATUS.get(str(sn), StatusChamado.ABERTO),
                detalhe=str(ev["detalhe"]) if ev.get("detalhe") is not None else None,
                registrado_em=_parse_dt(ev.get("criado_em")) or datetime.now(UTC),
                visivel_solicitante=visivel,
            ))
        return tuple(saida)
