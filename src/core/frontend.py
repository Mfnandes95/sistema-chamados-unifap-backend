"""Integração do frontend estático (prototipos-telas-chamados-unifap) sem alterar seus arquivos.

Serve `frontend/index.html` na raiz injetando `/bridge.js` em memória na resposta HTTP,
conectando o estado síncrono `window.DB` do protótipo aos endpoints reais `/api/v1/*`.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

BRIDGE_JS = r"""/* Ponte não-invasiva entre window.DB (frontend) e a API FastAPI (/api/v1/*). */
(function () {
  'use strict';
  if (!window.DB) return;

  const TOKEN_KEY = 'unifap-api-jwt';
  const MAP_KEY = 'unifap-api-protocolos';

  let modoPersistencia = 'memoria';
  let catalogoLocais = [];
  let catalogoCategorias = [];

  async function detectarModo() {
    try {
      const r = await fetch('/api/v1/info');
      if (r.ok) {
        const d = await r.json();
        modoPersistencia = d.persistencia || 'memoria';
      }
    } catch (e) { /* segue padrao */ }
  }

  function normTxt(s) {
    return String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/\s+/g, ' ').trim();
  }

  function localApi(ambId) {
    if (catalogoLocais.length) {
      // 1) O ambiente já é um código real do catálogo do backend
      const direto = catalogoLocais.find(l => l.id === ambId);
      if (direto) return direto.id;
      // 2) Ambiente legado do protótipo: casa pelo nome exato (ex.: "Sala B-204")
      const p = DB.localPartes(ambId);
      if (p) {
        const porNome = catalogoLocais.find(l => normTxt(l.nome) === normTxt(p.ambiente.nome));
        if (porNome) return porNome.id;
      }
      // 3) Último recurso: mesmo tipo de ambiente
      const tipo = p ? (p.ambiente.tipo || '').toLowerCase() : '';
      const alvoTipo = tipo.includes('laborat') ? 'LABORATORIO'
        : tipo.includes('audit') ? 'AUDITORIO'
        : tipo.includes('sala') ? 'SALA' : 'AREA_COMUM';
      const achado = catalogoLocais.find(l => l.tipo === alvoTipo) || catalogoLocais[0];
      return achado.id;
    }
    return ambId;
  }

  const TIPO_LOCAL_FRONT = {
    SALA: 'Sala de aula', LABORATORIO: 'Laboratório', AUDITORIO: 'Auditório', AREA_COMUM: 'Área comum'
  };

  function slugId(s) { return normTxt(s).replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'x'; }

  // Substitui o catálogo fictício do protótipo pelo catálogo real (Supabase/backend),
  // para que o local escolhido no formulário seja exatamente o local salvo no chamado.
  const CATEGORIA_META_PADRAO = {
    predial: { icon: 'construction', setor: 'Manutenção predial', exemplo: 'Portas, janelas, forro, pintura, vazamentos' },
    eletrica: { icon: 'bolt', setor: 'Elétrica', exemplo: 'Tomadas, lâmpadas, disjuntores, fiação' },
    refrig: { icon: 'mode_fan', setor: 'Refrigeração', exemplo: 'Ar-condicionado, bebedouros, ventiladores' },
    ti: { icon: 'lan', setor: 'Tecnologia da informação', exemplo: 'Rede, projetores, computadores de sala' },
    limpeza: { icon: 'cleaning_services', setor: 'Limpeza', exemplo: 'Sujeira acumulada, lixo, banheiros' }
  };

  function aplicarCatalogoNoFront() {
    let mudou = false;
    if (catalogoLocais.length) {
      const campi = [], blocos = [], andares = [], ambientes = [];
      const vistos = new Set();
      const ordenados = catalogoLocais.slice().sort((a, b) =>
        String(a.campus || '').localeCompare(String(b.campus || ''), 'pt-BR')
        || String(a.bloco).localeCompare(String(b.bloco), 'pt-BR')
        || (a.andar - b.andar)
        || String(a.nome).localeCompare(String(b.nome), 'pt-BR', { numeric: true }));
      for (const l of ordenados) {
        const campusNome = l.campus || 'Campus principal';
        const cid = 'c-' + slugId(campusNome);
        if (!vistos.has(cid)) { vistos.add(cid); campi.push({ id: cid, nome: campusNome, codigo: campusNome.slice(0, 3).toUpperCase(), ativo: true }); }
        const bid = cid + '--b-' + slugId(l.bloco);
        if (!vistos.has(bid)) { vistos.add(bid); blocos.push({ id: bid, campus: cid, nome: l.bloco, codigo: l.bloco, ativo: true }); }
        const aid = bid + '--a-' + l.andar;
        if (!vistos.has(aid)) { vistos.add(aid); andares.push({ id: aid, bloco: bid, nome: l.andar === 0 ? 'Térreo' : l.andar + 'º andar', ativo: true }); }
        ambientes.push({ id: l.id, andar: aid, nome: l.nome, codigo: l.id, tipo: TIPO_LOCAL_FRONT[l.tipo] || 'Área comum', ativo: true });
      }
      const antes = JSON.stringify(DB.s.ambientes.map(a => a.id));
      DB.s.campi = campi; DB.s.blocos = blocos; DB.s.andares = andares; DB.s.ambientes = ambientes;
      if (antes !== JSON.stringify(ambientes.map(a => a.id))) mudou = true;
    }
    if (catalogoCategorias.length) {
      const catsReais = [];
      const vistas = new Set();
      for (const c of catalogoCategorias) {
        const fid = categoriaParaFront(c.id);
        if (vistas.has(fid)) continue;
        vistas.add(fid);
        const meta = CATEGORIA_META_PADRAO[fid] || { icon: 'category', setor: 'Manutenção predial', exemplo: 'Solicitações desta categoria' };
        catsReais.push({ id: fid, nome: c.nome, icon: meta.icon, setor: meta.setor, ativo: true, exemplo: meta.exemplo });
      }
      if (catsReais.length) {
        const antesCat = JSON.stringify(DB.s.categorias.map(c => c.id + ':' + c.ativo));
        DB.s.categorias = catsReais;
        if (antesCat !== JSON.stringify(catsReais.map(c => c.id + ':' + c.ativo))) mudou = true;
      }
    }
    return mudou;
  }

  let promessaCatalogo = null;

  async function garantirCatalogo(forcar) {
    if (!forcar && catalogoLocais.length && catalogoCategorias.length) return false;
    if (promessaCatalogo) return promessaCatalogo;
    promessaCatalogo = (async () => {
      const buscarLocais = forcar || !catalogoLocais.length;
      const buscarCats = forcar || !catalogoCategorias.length;
      const [rl, rc] = await Promise.all([
        buscarLocais ? api('GET', '/catalogo/locais') : Promise.resolve(null),
        buscarCats ? api('GET', '/catalogo/categorias') : Promise.resolve(null)
      ]);
      if (rl && rl.ok && Array.isArray(rl.data) && rl.data.length) {
        catalogoLocais = rl.data;
      }
      if (rc && rc.ok && Array.isArray(rc.data) && rc.data.length) {
        catalogoCategorias = rc.data;
      }
      return aplicarCatalogoNoFront();
    })().finally(() => {
      promessaCatalogo = null;
    });
    return promessaCatalogo;
  }

  function categoriaApi(catId) {
    if (catalogoCategorias.length) {
      const pistas = {
        eletrica: 'ELETRIC',
        refrig: 'REFRIG',
        ti: 'TECNOLOGIA',
        predial: 'PREDIAL',
        limpeza: 'LIMPEZA',
        jardim: 'PREDIAL'
      };
      const pista = pistas[catId] || '';
      const catFront = DB.cat(catId);
      const achada = (catFront && catalogoCategorias.find(c => normTxt(c.nome) === normTxt(catFront.nome)))
        || catalogoCategorias.find(c =>
          (pista && c.id.includes(pista)) || (catId === 'refrig' && c.id.includes('CLIMAT')) || (catId === 'ti' && c.id === 'TI')
        ) || catalogoCategorias[0];
      return achada.id;
    }
    return 'ELETRICA';
  }

  function executorIdApi(uId) {
    if (uId && /^[0-9a-f-]{32,36}$/i.test(uId)) return uId;
    const exeReal = DB.s.usuarios.find(u => u.perfis.includes('executor') && /^[0-9a-f-]{32,36}$/i.test(u.id));
    if (exeReal) return exeReal.id;
    const u = uId && DB.user(uId);
    if (u && (u.setor || '').toLowerCase().includes('tecnologia')) return 'u-exe-2';
    return 'u-exe-1';
  }

  function loadMap() {
    try { return JSON.parse(sessionStorage.getItem(MAP_KEY) || '{}'); } catch (e) { return {}; }
  }
  function saveMap(m) {
    try { sessionStorage.setItem(MAP_KEY, JSON.stringify(m)); } catch (e) { /* ok */ }
  }
  function getToken() {
    try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; }
  }
  function setToken(t) {
    try {
      if (t) sessionStorage.setItem(TOKEN_KEY, t);
      else sessionStorage.removeItem(TOKEN_KEY);
    } catch (e) { /* ok */ }
  }

  function encerrarSessaoExpirada() {
    setToken('');
    saveMap({});
    DB.s.chamados = [];
    DB.s.usuarios = [];
    DB.s.sessao = null;
    originalSave();
    anterior = snapshot();
    if (!String(location.hash || '').startsWith('#/login')) {
      location.hash = '#/login?expirou';
    }
  }

  async function api(method, path, body) {
    const headers = { 'Content-Type': 'application/json' };
    const tok = getToken();
    if (tok) headers.Authorization = 'Bearer ' + tok;
    let res;
    try {
      res = await fetch('/api/v1' + path, {
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined
      });
    } catch (e) {
      const falha = { ok: false, status: 0, data: { mensagem: 'Sem conexão com o servidor. Verifique sua internet e tente novamente.' } };
      if (window.UnifapApi) window.UnifapApi.ultimo = { method, path, status: 0, data: falha.data };
      return falha;
    }
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
    if (window.UnifapApi) window.UnifapApi.ultimo = { method, path, status: res.status, data };
    if (res.status === 401 && tok && !path.startsWith('/auth/login')) {
      encerrarSessaoExpirada();
    }
    return { ok: res.ok, status: res.status, data };
  }

  function mensagemErro(r, padrao) {
    if (!r) return padrao;
    if (r.status === 401) return 'Sua sessão expirou. Saia e entre novamente para continuar.';
    if (r.status === 403) return (r.data && r.data.mensagem) || 'Seu perfil não tem permissão para esta ação.';
    if (r.status === 429) return 'Muitas tentativas em pouco tempo. Aguarde alguns segundos e tente de novo.';
    const d = r.data;
    if (d && typeof d === 'object') {
      if (d.mensagem) return d.mensagem;
      if (Array.isArray(d.detalhes) && d.detalhes.length) return d.detalhes.map(x => x.msg || x.mensagem || String(x)).join(' ');
      if (Array.isArray(d.detail) && d.detail.length) return d.detail.map(x => x.msg || String(x)).join(' ');
    }
    return padrao;
  }

  function avisar(r, padrao) {
    if (r && !r.ok && window.UI && UI.toast) UI.toast(mensagemErro(r, padrao), 'err');
    return !!(r && r.ok);
  }

  const STATUS_API_PARA_FRONT = {
    ABERTO: 'triagem',
    ATRIBUIDO: 'atribuido',
    EM_ATENDIMENTO: 'atendimento',
    REENCAMINHADO: 'reencaminhado',
    RESOLVIDO: 'resolvido',
    REABERTO: 'reencaminhado',
    FECHADO: 'concluido',
    CANCELADO: 'cancelado'
  };

  const PRIO_API_PARA_FRONT = {
    BAIXA: 'baixa',
    MEDIA: 'media',
    ALTA: 'alta',
    CRITICA: 'critica'
  };

  function categoriaParaFront(catApi) {
    const s = String(catApi || '').toUpperCase();
    if (s.includes('ELETRIC')) return 'eletrica';
    if (s.includes('REFRIG') || s.includes('CLIMAT')) return 'refrig';
    if (s.includes('TECNOLOGIA') || s === 'TI') return 'ti';
    if (s.includes('LIMPEZA')) return 'limpeza';
    return 'predial';
  }

  function ambienteParaFront(localApiId) {
    const s = String(localApiId || '').toUpperCase();
    if (DB.amb(s)) return s;
    if (DB.amb(localApiId)) return localApiId;
    if (s.includes('204')) return 'mz-b-2-x1';
    if (s.includes('LAB1')) return 'mz-c-1-x1';
    if (s.includes('LAB2')) return 'mz-c-1-x1';
    if (s.includes('LABQ')) return 'mz-c-0-x1';
    if (s.includes('AUD')) return 'mz-a-0-x1';
    return (DB.s.ambientes[0] && DB.s.ambientes[0].id) || 'mz-b-2-x1';
  }

  function garantirUsuarioLocal(id, nomeFallback, perfilHint, setorHint) {
    if (!id) return;
    const u = DB.user(id);
    if (!u) {
      DB.s.usuarios.push({
        id,
        nome: nomeFallback || 'Usuário UNIFAP',
        login: id.slice(0, 8),
        ident: id.slice(0, 8),
        tipo: perfilHint === 'executor' ? 'Servidor' : 'Discente',
        vinculoAtivo: true,
        acessoAtivo: true,
        perfis: perfilHint === 'executor' ? ['executor', 'solicitante'] : ['solicitante'],
        setor: setorHint || ''
      });
    } else if (nomeFallback && (u.nome === 'Solicitante' || u.nome === 'Executor' || u.nome === 'Equipe' || u.nome === 'Usuário UNIFAP')) {
      u.nome = nomeFallback;
    }
  }

  let sincronizando = false;
  let escritasEmAndamento = 0;
  let geracaoEscrita = 0;
  let ressincronizar = false;
  let renderPendente = false;

  // Verdadeiro quando o usuário está preenchendo algum formulário na tela atual.
  // Nesses casos a atualização periódica NÃO pode redesenhar a tela (apagaria o que foi digitado).
  function telaComEdicao() {
    if (document.querySelector('dialog[open]')) return true;
    const main = document.getElementById('main');
    if (!main) return false;
    if (main.querySelector('[data-submit]:disabled')) return true;
    const ae = document.activeElement;
    if (ae && main.contains(ae) && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName) && ae.type !== 'file') return true;
    if (main.querySelector('[data-files] li')) return true;
    for (const el of main.querySelectorAll('input, textarea, select')) {
      if (el.disabled || el.type === 'file' || el.type === 'hidden') continue;
      if (el.tagName === 'SELECT') {
        const opts = [...el.options];
        const temPadrao = opts.some(o => o.defaultSelected);
        if (temPadrao ? opts.some(o => o.selected !== o.defaultSelected) : el.selectedIndex > 0) return true;
      } else if (el.type === 'checkbox' || el.type === 'radio') {
        if (el.checked !== el.defaultChecked) return true;
      } else if (el.value !== el.defaultValue) {
        return true;
      }
    }
    return false;
  }

  function renderSeguro() {
    if (!(window.App && App.render)) return;
    if (telaComEdicao()) { renderPendente = true; return; }
    renderPendente = false;
    const y = window.scrollY;
    App.render();
    window.scrollTo(0, y);
  }

  // Atualiza os chamados existentes NO MESMO OBJETO (preserva referências usadas pelas telas abertas,
  // evitando que ações feitas depois de uma sincronização sejam perdidas).
  // Quando a listagem retorna apenas o resumo (_detalhado === false), preserva anexos/histórico
  // já carregados de um chamado detalhado se `atualizadoEm` não mudou.
  function mesclarChamados(reais) {
    const existentes = new Map(DB.s.chamados.map(c => [c.id, c]));
    return reais.map(r => {
      const ex = existentes.get(r.id);
      if (!ex) return r;
      if (!r._detalhado && ex._detalhado && ex.atualizadoEm && r.atualizadoEm && ex.atualizadoEm === r.atualizadoEm) {
        const preservados = {
          anexos: ex.anexos,
          historico: ex.historico,
          avaliacao: ex.avaliacao,
          _detalhado: true
        };
        Object.assign(ex, r, preservados);
        return ex;
      }
      for (const k of Object.keys(ex)) if (!(k in r)) delete ex[k];
      Object.assign(ex, r);
      return ex;
    });
  }

  function montarChamadoResumo(resumo) {
    const proto = resumo.protocolo;
    const catFront = categoriaParaFront(resumo.categoria_id);
    const catObj = DB.cat(catFront);
    const estadoFront = STATUS_API_PARA_FRONT[resumo.status] || 'triagem';
    garantirUsuarioLocal(resumo.solicitante_id, 'Solicitante');
    if (resumo.executor_id) garantirUsuarioLocal(resumo.executor_id, 'Executor', 'executor');

    // Histórico sintético mínimo para trilha/relatórios na listagem, sem chamar /historico.
    const historicoMin = [{
      em: resumo.criado_em,
      autor: resumo.solicitante_id,
      tipo: 'estado',
      texto: 'Chamado aberto.',
      publico: true
    }];
    if (resumo.atribuido_em || resumo.executor_id) {
      historicoMin.push({
        em: resumo.atribuido_em || resumo.atualizado_em || resumo.criado_em,
        autor: resumo.executor_id || resumo.solicitante_id,
        tipo: 'estado',
        texto: `Atribuído à equipe ${catObj ? catObj.setor : 'responsável'}.`,
        publico: true
      });
    }
    if (resumo.resolvido_em || estadoFront === 'resolvido') {
      historicoMin.push({
        em: resumo.resolvido_em || resumo.atualizado_em || resumo.criado_em,
        autor: resumo.executor_id || resumo.solicitante_id,
        tipo: 'estado',
        texto: 'Marcado como resolvido.',
        publico: true
      });
    }
    if (resumo.fechado_em || estadoFront === 'concluido') {
      historicoMin.push({
        em: resumo.fechado_em || resumo.atualizado_em || resumo.criado_em,
        autor: resumo.solicitante_id,
        tipo: 'estado',
        texto: 'Chamado concluído.',
        publico: true
      });
    }

    return {
      id: proto,
      categoria: catFront,
      ambiente: ambienteParaFront(resumo.local_id),
      localNome: resumo.local_nome || '',
      campus: resumo.campus || '',
      bloco: resumo.bloco || '',
      autor: resumo.solicitante_id,
      impedeAula: !!resumo.impacta_aulas,
      prioridade: PRIO_API_PARA_FRONT[resumo.prioridade] || 'media',
      estado: estadoFront,
      descricao: resumo.descricao || '',
      criadoEm: resumo.criado_em,
      atualizadoEm: resumo.atualizado_em,
      equipe: resumo.executor_id && catObj ? catObj.setor : '',
      executor: resumo.executor_id || '',
      qtdAnexos: Number(resumo.qtd_evidencias || 0),
      anexos: [],
      avaliacao: resumo.nota_avaliacao ? { nota: resumo.nota_avaliacao, comentario: '' } : undefined,
      historico: historicoMin,
      _detalhado: false
    };
  }

  function montarChamadoDetalhado(d, histApi) {
    const proto = d.protocolo;
    garantirUsuarioLocal(d.solicitante_id, d.solicitante_nome || 'Solicitante');
    if (d.executor_id) garantirUsuarioLocal(d.executor_id, d.executor_nome || 'Executor', 'executor');

    const catFront = categoriaParaFront(d.categoria_id);
    const catObj = DB.cat(catFront);

    const formatarEvento = (h) => {
      const acao = String(h.acao || '').toUpperCase();
      const det = h.detalhe ? String(h.detalhe).trim() : '';
      if (acao === 'ABERTURA') {
        return { tipo: 'estado', publico: true, texto: det ? `Chamado aberto. ${det.replace(/CRITICA|ALTA/gi, 'alta').replace(/MEDIA/gi, 'média').replace(/BAIXA/gi, 'baixa')}.` : 'Chamado aberto.' };
      }
      if (acao === 'ATRIBUICAO') {
        const mExe = det.match(/Executor\s+([0-9a-f-]{8,36}|[\w-]+)/i);
        const exeId = mExe ? mExe[1] : d.executor_id;
        const exeUser = exeId ? DB.user(exeId) : null;
        const nomeExe = exeUser && exeUser.nome !== 'Executor' ? exeUser.nome : '';
        const setor = catObj ? catObj.setor : 'equipe responsável';
        return { tipo: 'estado', publico: true, texto: `Atribuído à equipe ${setor}${nomeExe ? ` (${nomeExe})` : ''}.` };
      }
      if (acao === 'OBSERVACAO_ATRIBUICAO') {
        return { tipo: 'comentario', publico: false, texto: det || 'Observação interna registrada na atribuição.' };
      }
      if (acao === 'INICIO_ATENDIMENTO') {
        return { tipo: 'estado', publico: true, texto: 'Atendimento iniciado.' };
      }
      if (acao === 'RESOLUCAO') {
        return { tipo: 'estado', publico: true, texto: det ? `Marcado como resolvido. ${det}` : 'Marcado como resolvido.' };
      }
      if (acao === 'AVALIACAO_FECHAMENTO') {
        return { tipo: 'avaliacao', publico: true, texto: det ? `Avaliação registrada: ${det.replace(/^Nota\s*/i, '')} de 5.` : 'Chamado concluído e avaliado.' };
      }
      if (acao === 'FECHAMENTO_AUTOMATICO') {
        return { tipo: 'estado', publico: true, texto: det ? `Concluído automaticamente. ${det}` : 'Concluído automaticamente após o prazo.' };
      }
      if (acao === 'REABERTURA') {
        return { tipo: 'estado', publico: true, texto: det ? `Reencaminhado pelo solicitante: ${det}` : 'Chamado reaberto pelo solicitante.' };
      }
      if (acao === 'REENCAMINHAMENTO') {
        return { tipo: 'estado', publico: true, texto: det ? `Reencaminhado: ${det}` : 'Reencaminhado para nova triagem.' };
      }
      if (acao === 'AJUSTE_PRIORIDADE') {
        return { tipo: 'estado', publico: true, texto: det ? `Prioridade ajustada: ${det}` : 'Prioridade ajustada.' };
      }
      if (acao === 'CANCELAMENTO') {
        return { tipo: 'estado', publico: true, texto: det ? `Cancelado: ${det}` : 'Cancelado.' };
      }
      if (acao === 'EVIDENCIA') {
        return { tipo: 'anexo', publico: true, texto: det ? `Evidência anexada: ${det}` : 'Evidência anexada.' };
      }
      if (acao.includes('COMENTARIO')) {
        return { tipo: 'comentario', publico: !acao.includes('INTERNO'), texto: det };
      }
      return { tipo: 'estado', publico: !acao.includes('INTERNO'), texto: det ? `${h.acao}: ${det}` : h.acao };
    };

    const historicoFront = [];
    for (const h of histApi) {
      garantirUsuarioLocal(h.ator_id, 'Equipe');
      const ev = formatarEvento(h);
      // Comentários internos em chamado_historico vêm sem detalhe; o texto real vem em d.comentarios
      if (ev.tipo === 'comentario' && !ev.texto) continue;
      historicoFront.push({
        em: h.registrado_em,
        autor: h.ator_id,
        tipo: ev.tipo,
        texto: ev.texto,
        publico: ev.publico
      });
    }
    for (const com of (d.comentarios || [])) {
      garantirUsuarioLocal(com.autor_id, 'Equipe');
      const jaTem = historicoFront.some(x => x.texto === com.texto && x.autor === com.autor_id);
      if (!jaTem && com.texto) {
        historicoFront.push({
          em: com.criado_em,
          autor: com.autor_id,
          tipo: 'comentario',
          texto: com.texto,
          publico: !com.interno
        });
      }
    }
    historicoFront.sort((a, b) => String(a.em || '').localeCompare(String(b.em || '')));
    if (!historicoFront.length) {
      historicoFront.push({
        em: d.criado_em, autor: d.solicitante_id, tipo: 'estado',
        texto: 'Chamado aberto.', publico: true
      });
    }
    const anexos = (d.evidencias || []).map(e => ({
      apiId: e.id,
      nome: e.nome_arquivo,
      tipo: (e.content_type || '').startsWith('video') ? 'video' : 'image',
      tamanho: +(e.tamanho_bytes / 1048576).toFixed(1) || 0.1
    }));
    return {
      id: proto,
      categoria: catFront,
      ambiente: ambienteParaFront(d.local_id),
      autor: d.solicitante_id,
      impedeAula: !!d.impacta_aulas,
      prioridade: PRIO_API_PARA_FRONT[d.prioridade] || 'media',
      estado: STATUS_API_PARA_FRONT[d.status] || 'triagem',
      descricao: d.descricao,
      criadoEm: d.criado_em,
      atualizadoEm: d.atualizado_em,
      equipe: d.executor_id && catObj ? catObj.setor : '',
      executor: d.executor_id || '',
      qtdAnexos: anexos.length,
      anexos,
      avaliacao: d.avaliacao ? { nota: d.avaliacao.nota, comentario: d.avaliacao.comentario || '' } : undefined,
      historico: historicoFront,
      _detalhado: true
    };
  }

  let ultimaSyncEm = 0;
  const detalhesEmAndamento = new Map();

  function protocoloDaRota() {
    const h = String(location.hash || '').split('?')[0];
    const m = h.match(/^#\/(?:chamado|operacao|atendimento|fila)\/([\w-]+)(?:\/atribuir)?$/);
    return m ? m[1] : null;
  }

  // Sob demanda: busca /chamados/{id} e /chamados/{id}/historico apenas quando o usuário abre um chamado.
  async function carregarDetalheChamado(protocolo) {
    if (!protocolo || !getToken()) return null;
    if (detalhesEmAndamento.has(protocolo)) return detalhesEmAndamento.get(protocolo);
    const p = (async () => {
      const geracaoInicial = geracaoEscrita;
      if (promessaCatalogo) await promessaCatalogo.catch(() => {});
      const [rd, rh] = await Promise.all([
        api('GET', '/chamados/' + encodeURIComponent(protocolo)),
        api('GET', '/chamados/' + encodeURIComponent(protocolo) + '/historico')
      ]);
      if (!rd.ok || !rd.data || escritasEmAndamento > 0 || geracaoInicial !== geracaoEscrita) return null;
      const histApi = rh.ok && Array.isArray(rh.data) ? rh.data : [];
      const detalhado = montarChamadoDetalhado(rd.data, histApi);
      const mapa = loadMap();
      mapa[detalhado.id] = detalhado.id;
      saveMap(mapa);
      const ex = DB.chamado(detalhado.id);
      if (ex) {
        Object.assign(ex, detalhado);
      } else {
        DB.s.chamados.unshift(detalhado);
      }
      originalSave();
      anterior = snapshot();
      renderSeguro();
      return detalhado;
    })().catch(err => {
      console.warn('[UNIFAP Bridge detail]', err);
      return null;
    }).finally(() => {
      detalhesEmAndamento.delete(protocolo);
    });
    detalhesEmAndamento.set(protocolo, p);
    return p;
  }

  async function carregarChamadosDoBackend() {
    if (!getToken()) return;
    if (sincronizando || escritasEmAndamento > 0) { ressincronizar = true; return; }
    sincronizando = true;
    ressincronizar = false;
    const geracaoInicial = geracaoEscrita;
    const obsoleto = () => escritasEmAndamento > 0 || geracaoInicial !== geracaoEscrita;
    try {
      const ehAdmin = DB.can('admin');
      const ehGestor = !ehAdmin && DB.can('gestor');
      // Dispara listagem de usuários/executores e listagem de chamados em paralelo (sem N+1).
      const [rPessoas, rl] = await Promise.all([
        ehAdmin ? api('GET', '/usuarios')
          : ehGestor ? api('GET', '/triagem/executores')
          : Promise.resolve(null),
        api('GET', '/chamados?limite=100')
      ]);
      if (promessaCatalogo) await promessaCatalogo.catch(() => {});
      if (obsoleto()) return;

      if (ehAdmin && rPessoas && rPessoas.ok && Array.isArray(rPessoas.data)) {
        DB.s.usuarios = rPessoas.data.map(u => ({
          id: u.id, nome: u.nome, login: u.matricula, ident: u.matricula, email: u.email,
          tipo: u.perfil === 'SOLICITANTE' ? 'Discente' : 'Servidor',
          vinculoAtivo: u.vinculo_ativo, acessoAtivo: u.vinculo_ativo,
          perfis: u.perfil === 'ADMIN' ? ['admin', 'gestor', 'solicitante']
            : u.perfil === 'GESTOR' ? ['gestor', 'solicitante']
            : u.perfil === 'EXECUTOR' ? ['executor', 'solicitante'] : ['solicitante'],
          setor: u.setor || ''
        }));
      } else if (ehGestor && rPessoas && rPessoas.ok && Array.isArray(rPessoas.data)) {
        for (const ex of rPessoas.data) {
          const atual = DB.user(ex.id);
          if (!atual) {
            DB.s.usuarios.push({
              id: ex.id, nome: ex.nome, login: ex.id.slice(0, 8), ident: ex.id.slice(0, 8),
              tipo: 'Servidor', vinculoAtivo: ex.vinculo_ativo !== false,
              acessoAtivo: ex.vinculo_ativo !== false, perfis: ['executor', 'solicitante'],
              setor: ex.setor || ''
            });
          } else {
            atual.nome = ex.nome || atual.nome;
            atual.setor = ex.setor || '';
            atual.acessoAtivo = ex.vinculo_ativo !== false;
            atual.vinculoAtivo = ex.vinculo_ativo !== false;
            if (!atual.perfis.includes('executor')) atual.perfis.push('executor');
          }
        }
      }

      if (!rl.ok || !Array.isArray(rl.data) || obsoleto()) return;

      const mapa = loadMap();
      const reais = [];
      for (const resumo of rl.data) {
        if (!resumo || !resumo.protocolo) continue;
        const c = montarChamadoResumo(resumo);
        reais.push(c);
        mapa[c.id] = c.id;
      }

      if (obsoleto()) return;
      saveMap(mapa);
      ultimaSyncEm = Date.now();
      const antesJson = JSON.stringify(DB.s.chamados);
      const mesclados = mesclarChamados(reais);
      if (antesJson !== JSON.stringify(mesclados)) {
        DB.s.chamados = mesclados;
        originalSave();
        anterior = snapshot();
        renderSeguro();
      }
    } catch (err) {
      console.warn('[UNIFAP Bridge sync]', err);
    } finally {
      sincronizando = false;
      if (ressincronizar) {
        ressincronizar = false;
        setTimeout(() => { carregarChamadosDoBackend().catch(() => {}); }, 400);
      }
    }
  }

  let promessaInicio = null;
  let usuarioInicio = null;

  async function autenticarSessao(userId) {
    if (!userId || !getToken()) return;
    if (promessaInicio && usuarioInicio === userId) return promessaInicio;
    usuarioInicio = userId;
    promessaInicio = (async () => {
      // Carrega /info, catálogo (locais + categorias), usuários/executores e /chamados?limite=100 em paralelo.
      const [, mudouCatalogo] = await Promise.all([
        detectarModo(),
        garantirCatalogo(true),
        carregarChamadosDoBackend()
      ]);
      if (mudouCatalogo) { originalSave(); renderSeguro(); }
      const proto = protocoloDaRota();
      if (proto) {
        await carregarDetalheChamado(proto);
      }
    })().finally(() => {
      promessaInicio = null;
    });
    return promessaInicio;
  }

  async function atualizarUsuarioApi(id, dados) {
    return api('PATCH', '/usuarios/' + encodeURIComponent(id), dados);
  }

  function payloadChamado(c) {
    const base = String(c.descricao || '').trim();
    const desc = base.length >= 20
      ? base
      : (base + ' (detalhamento adicional registrado)').slice(0, 1000);
    return {
      descricao: desc.slice(0, 1000),
      local_id: localApi(c.ambiente),
      categoria_id: categoriaApi(c.categoria),
      equipamento: null,
      impacta_aulas: !!c.impedeAula
    };
  }

  async function enviarEvidencias(protocolo, itens) {
    const tok = getToken();
    const anexos = [];
    let falhas = 0;
    for (const item of itens || []) {
      if (item.raw && tok) {
        try {
          const fd = new FormData();
          fd.append('arquivo', item.raw, item.name);
          const rUp = await fetch('/api/v1/chamados/' + encodeURIComponent(protocolo) + '/evidencias', {
            method: 'POST', headers: { Authorization: 'Bearer ' + tok }, body: fd
          });
          if (!rUp.ok) { falhas += 1; continue; }
          const d = await rUp.json().catch(() => ({}));
          if (d && d.id) {
            window.UnifapMediaCache = window.UnifapMediaCache || {};
            try { window.UnifapMediaCache[protocolo + ':' + d.id] = URL.createObjectURL(item.raw); } catch (e) { /* ok */ }
          }
          anexos.push({ apiId: d.id || null, nome: item.name, tipo: item.video ? 'video' : 'image', tamanho: +(item.size / 1048576).toFixed(1) || 0.1 });
        } catch (e) { falhas += 1; }
      } else if (item.driveUrl) {
        const rGd = await api('POST', '/chamados/' + encodeURIComponent(protocolo) + '/evidencias/google-drive', {
          url: item.driveUrl,
          nome_arquivo: item.name
        });
        if (!rGd.ok) { falhas += 1; continue; }
        const d = rGd.data || {};
        anexos.push({ apiId: d.id || null, nome: d.nome_arquivo || item.name, tipo: String(d.content_type || '').startsWith('video') ? 'video' : 'image', tamanho: +((d.tamanho_bytes || 0) / 1048576).toFixed(1) || 0.1 });
      }
    }
    return { anexos, falhas };
  }

  // Criação síncrona usada pela tela "Abrir chamado": só confirma ao usuário depois que o
  // backend salvou de fato. Em caso de erro, o formulário permanece preenchido.
  async function criarChamadoApi(dados) {
    if (!getToken()) {
      return { ok: false, mensagem: 'Sua sessão expirou. Saia e entre novamente para enviar o chamado.' };
    }
    escritasEmAndamento += 1;
    geracaoEscrita += 1;
    try {
      await garantirCatalogo(false);
      const r = await api('POST', '/chamados', payloadChamado(dados));
      if (!r.ok || !r.data || !r.data.protocolo) {
        return { ok: false, mensagem: mensagemErro(r, 'Não foi possível registrar o chamado no servidor. Seus dados foram mantidos; tente novamente.') };
      }
      const protocolo = r.data.protocolo;
      const mapa = loadMap();
      mapa[protocolo] = protocolo;
      saveMap(mapa);
      const up = await enviarEvidencias(protocolo, dados.arquivos);
      return {
        ok: true,
        protocolo,
        prioridade: PRIO_API_PARA_FRONT[r.data.prioridade] || null,
        criadoEm: r.data.criado_em || null,
        anexos: up.anexos,
        falhas: up.falhas
      };
    } finally {
      escritasEmAndamento = Math.max(0, escritasEmAndamento - 1);
    }
  }

  async function sincronizarNovoChamado(c) {
    const mapa = loadMap();
    if (mapa[c.id]) return;
    await garantirCatalogo(false);
    const r = await api('POST', '/chamados', payloadChamado(c));
    if (!r.ok || !r.data || !r.data.protocolo) {
      avisar(r, 'Não foi possível salvar o chamado no servidor.');
      return;
    }
    const protocolo = r.data.protocolo;
    mapa[c.id] = protocolo;
    mapa[protocolo] = protocolo;
    saveMap(mapa);
    const pendentes = (window.UnifapPendingUploads && window.UnifapPendingUploads[c.id]) || [];
    if (pendentes.length) {
      delete window.UnifapPendingUploads[c.id];
      const up = await enviarEvidencias(protocolo, pendentes);
      if (up.falhas && window.UI && UI.toast) {
        UI.toast(up.falhas + ' evidência(s) não puderam ser salvas no servidor. Tente anexar novamente nos detalhes do chamado.', 'err');
      }
    }
  }

  async function sincronizarAlteracao(antes, depois) {
    const mapa = loadMap();
    const protocolo = mapa[depois.id];
    if (!protocolo) return;

    if (antes.estado !== depois.estado) {
      const novosHist = depois.historico.slice(antes.historico.length);
      if (depois.estado === 'atribuido') {
        const obsEv = novosHist.find(h => h.publico === false);
        const rAt = await api('POST', '/triagem/' + protocolo + '/atribuir', {
          executor_id: executorIdApi(depois.executor),
          observacao: obsEv ? obsEv.texto : null
        });
        avisar(rAt, 'Falha ao salvar atribuição no servidor.');
      } else if ((depois.estado === 'reencaminhado' || depois.estado === 'atendimento') && antes.estado === 'resolvido') {
        const evReab = novosHist.find(h => h.tipo === 'estado');
        const txtReab = evReab ? evReab.texto.replace(/^Solicitante informou que o problema continua:\s*/i, '').trim() : '';
        const motivoReab = txtReab.length >= 10 ? txtReab : 'Solicitante informou que o problema continua.';
        const rRb = await api('POST', '/chamados/' + protocolo + '/reabrir', { motivo: motivoReab });
        avisar(rRb, 'Falha ao reabrir chamado no servidor.');
      } else if (depois.estado === 'atendimento') {
        const rIn = await api('POST', '/chamados/' + protocolo + '/iniciar');
        avisar(rIn, 'Falha ao iniciar atendimento no servidor.');
      } else if (depois.estado === 'resolvido') {
        const solEv = novosHist.find(h => h.tipo === 'estado' || h.tipo === 'comentario');
        const txtSol = solEv ? solEv.texto.replace(/^Marcado como resolvido\.\s*/i, '').trim() : '';
        const texto = txtSol.length >= 10 ? txtSol : 'Atendimento concluído pela equipe técnica.';
        const rRes = await api('POST', '/chamados/' + protocolo + '/resolver', { solucao: texto });
        avisar(rRes, 'Falha ao registrar resolução no servidor.');
      } else if (depois.estado === 'concluido') {
        const nota = depois.avaliacao && depois.avaliacao.nota ? depois.avaliacao.nota : 5;
        const com = depois.avaliacao && depois.avaliacao.comentario
          ? depois.avaliacao.comentario
          : (!depois.avaliacao ? 'Concluído pelo solicitante sem nota.' : null);
        const rAv = await api('POST', '/chamados/' + protocolo + '/avaliacao', {
          nota,
          comentario: com
        });
        avisar(rAv, 'Não foi possível registrar a avaliação no servidor.');
      } else if (depois.estado === 'reencaminhado') {
        const evRe = novosHist.find(h => h.tipo === 'estado');
        const txtRe = evRe ? evRe.texto.replace(/^Reencaminhado para [^:]+:\s*/i, '').trim() : '';
        const rRe = await api('POST', '/triagem/' + protocolo + '/reencaminhar', {
          motivo: txtRe.length >= 10 ? txtRe : 'Reencaminhado pela equipe técnica para nova triagem.'
        });
        avisar(rRe, 'Falha ao reencaminhar chamado no servidor.');
      } else if (depois.estado === 'cancelado') {
        const evCa = novosHist.find(h => h.tipo === 'estado');
        const txtCa = evCa ? evCa.texto.replace(/^Cancelado pelo solicitante:?\s*/i, '').replace(/\.$/, '').trim() : '';
        const rCa = await api('POST', '/chamados/' + protocolo + '/cancelar', {
          motivo: txtCa.length >= 10 ? txtCa : 'Cancelado pelo solicitante na interface.'
        });
        avisar(rCa, 'Falha ao cancelar chamado no servidor.');
      }
      return;
    }

    // Novo comentário interno sem mudança de estado
    if (depois.historico.length > antes.historico.length) {
      const novos = depois.historico.slice(antes.historico.length);
      for (const h of novos) {
        if (h.tipo === 'comentario' && h.texto) {
          const rCm = await api('POST', '/chamados/' + protocolo + '/comentarios', {
            texto: h.texto,
            interno: h.publico === false
          });
          avisar(rCm, 'Falha ao registrar comentário no servidor.');
        }
      }
    }
  }

  function snapshot() {
    return {
      sessao: DB.s.sessao,
      chamados: DB.s.chamados.map(c => ({
        id: c.id,
        estado: c.estado,
        executor: c.executor,
        historicoLen: c.historico.length,
        historico: c.historico.slice(),
        avaliacao: c.avaliacao || null
      }))
    };
  }

  let anterior = snapshot();
  const originalSave = DB.save.bind(DB);

  DB.save = function () {
    originalSave();
    const atual = snapshot();
    const prev = anterior;
    anterior = atual;

    (async () => {
      const mudouSessao = prev.sessao !== atual.sessao;
      const prevById = new Map(prev.chamados.map(c => [c.id, c]));
      const pendentesNovos = [];
      const pendentesAlt = [];
      const mapaAtual = loadMap();
      for (const c of DB.s.chamados) {
        const antes = prevById.get(c.id);
        if (!antes) {
          if (!mapaAtual[c.id]) pendentesNovos.push(c);
        } else if (antes.estado !== c.estado || antes.historicoLen !== c.historico.length) {
          pendentesAlt.push([antes, c]);
        }
      }

      const temEscrita = pendentesNovos.length > 0 || pendentesAlt.length > 0;
      if (temEscrita) {
        escritasEmAndamento += 1;
        geracaoEscrita += 1;
      }
      try {
        if (mudouSessao) {
          if (!atual.sessao) {
            ultimaSyncEm = 0;
            detalhesEmAndamento.clear();
          } else {
            await autenticarSessao(atual.sessao);
          }
        }
        for (const c of pendentesNovos) {
          await sincronizarNovoChamado(c);
        }
        for (const [antes, c] of pendentesAlt) {
          await sincronizarAlteracao(antes, c);
        }
      } catch (err) {
        console.warn('[UNIFAP Bridge]', err);
      } finally {
        if (temEscrita) {
          escritasEmAndamento = Math.max(0, escritasEmAndamento - 1);
          const proto = protocoloDaRota();
          carregarChamadosDoBackend().then(() => {
            if (proto) carregarDetalheChamado(proto).catch(() => {});
          }).catch(() => {});
        }
      }
    })();
  };

  if (DB.s.sessao && getToken()) {
    autenticarSessao(DB.s.sessao).catch(() => {});
  }
  window.addEventListener('hashchange', () => {
    renderPendente = false;
    if (!DB.s.sessao || !getToken()) return;
    const proto = protocoloDaRota();
    if (proto) {
      carregarDetalheChamado(proto).catch(() => {});
      return;
    }
    // Evita ressincronização duplicada logo após o login (quando location.hash vai para #/painel).
    if (!promessaInicio && (Date.now() - ultimaSyncEm) > 5000) {
      carregarChamadosDoBackend().catch(() => {});
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && DB.s.sessao && getToken() && !promessaInicio && (Date.now() - ultimaSyncEm) > 5000) {
      const proto = protocoloDaRota();
      if (proto) carregarDetalheChamado(proto).catch(() => {});
      else carregarChamadosDoBackend().catch(() => {});
    }
  });
  const tentarRenderPendente = () => {
    if (!renderPendente) return;
    setTimeout(() => {
      if (renderPendente && !telaComEdicao()) renderSeguro();
    }, 120);
  };
  document.addEventListener('focusout', tentarRenderPendente);
  const dlgGlobal = document.getElementById('dialog');
  if (dlgGlobal) dlgGlobal.addEventListener('close', tentarRenderPendente);
  setInterval(() => {
    if (DB.s.sessao && getToken() && !document.hidden && !promessaInicio && !sincronizando) {
      carregarChamadosDoBackend().catch(() => {});
    }
  }, 30000);

  window.UnifapApi = {
    get token() { return getToken(); },
    get protocolos() { return loadMap(); },
    sincronizar: carregarChamadosDoBackend,
    carregarDetalhe: carregarDetalheChamado,
    aguardarInicio: autenticarSessao,
    criarChamado: criarChamadoApi,
    atualizarUsuario: atualizarUsuarioApi,
    garantirCatalogo,
    ultimo: null,
    api
  };
})();
"""


def montar_frontend(
    app: FastAPI,
    diretorio: Path = FRONTEND_DIR,
) -> bool:
    """Registra rotas do frontend estático e a ponte `/bridge.js` sem credenciais embutidas."""
    index_path = diretorio / "index.html"
    if not index_path.is_file():
        return False

    html_original = index_path.read_text(encoding="utf-8")
    injetado = False
    linhas_html: list[str] = []
    for linha in html_original.splitlines(keepends=True):
        linhas_html.append(linha)
        if not injetado and '<script src="js/data.js' in linha:
            linhas_html.append('  <script src="/bridge.js"></script>\n')
            injetado = True
    html_servido = (
        "".join(linhas_html)
        if injetado
        else html_original.replace("</body>", '  <script src="/bridge.js"></script>\n</body>', 1)
    )

    @app.get("/", include_in_schema=False)
    def frontend_index() -> HTMLResponse:
        return HTMLResponse(content=html_servido)

    @app.get("/bridge.js", include_in_schema=False)
    def frontend_bridge() -> Response:
        return Response(content=BRIDGE_JS, media_type="application/javascript; charset=utf-8")

    for pasta in ("css", "js", "assets"):
        sub = diretorio / pasta
        if sub.is_dir():
            app.mount(f"/{pasta}", StaticFiles(directory=str(sub)), name=f"frontend-{pasta}")

    return True
