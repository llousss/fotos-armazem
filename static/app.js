/* Fotos do Armazém: tela de envio (celular), filtros da consulta e confirmações. */
'use strict';

// Consulta: trocar o dia já filtra
document.querySelectorAll('[data-enviar-ao-mudar]').forEach(el => el.addEventListener('change', () => el.form.submit()));

// Formularios com data-confirmar (ex.: bloquear aparelho)
document.querySelectorAll('form[data-confirmar]').forEach(f => f.addEventListener('submit', e => {
  if (!confirm(f.dataset.confirmar)) e.preventDefault();
}));

// Copiar o link de liberação de um computador (fallback: só seleciona o texto)
document.querySelectorAll('[data-copiar]').forEach(b => b.addEventListener('click', async () => {
  const campo = document.getElementById(b.dataset.copiar);
  campo.select();
  try {
    await navigator.clipboard.writeText(campo.value);
    b.textContent = 'Copiado';
  } catch {
    b.textContent = 'Use Ctrl+C';
  }
}));

/* Envio. As fotos sobem para um rascunho no servidor assim que são escolhidas, em paralelo, enquanto a pessoa
   ainda confere a grade; só viram fotos da carga (consulta, pasta) quando ela toca em Finalizar, que por isso
   é instantâneo. Até lá qualquer foto pode ser removida. Recarregar a página retoma o rascunho. */
(() => {
  const main = document.querySelector('main[data-max-px]');
  if (!main) return;

  const CSRF = document.querySelector('meta[name="csrf-token"]').content;
  const MAX_PX = parseInt(main.dataset.maxPx, 10) || 0;
  const LADO_PREVIA = 208;  // miniatura da grade: nunca a foto inteira (50 fotos de 12 MP travam o celular)
  const MAX_ENVIOS = 4;     // envios ao mesmo tempo
  const $ = id => document.getElementById(id);
  const campoCarga = $('carga'), dica = $('dica-carga');
  const camera = $('camera'), galeria = $('galeria');
  const envio = $('envio'), grade = $('grade'), statusEnvio = $('status-envio');
  const barra = $('barra'), avisoLote = $('aviso-lote'), concluido = $('concluido');
  const btnFinalizar = $('finalizar'), btnDescartar = $('descartar');

  const fila = [];
  let travada = false, finalizarAoTerminar = false, finalizando = false;
  const orfas = new Set(); // fotos removidas da tela enquanto ainda subiam: o Finalizar espera elas serem apagadas

  const espera = ms => new Promise(r => setTimeout(r, ms));
  const plural = (n, um, varios) => `${n} ${n === 1 ? um : varios}`;

  // Mesmo critério do servidor (fotos.normalizar), para a pessoa ver o nome da pasta
  const normalizar = t => (t || '').normalize('NFKD').replace(/[̀-ͯ]/g, '').toUpperCase().trim()
    .replace(/[^A-Z0-9._-]+/g, '-').replace(/-{2,}/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 40).replace(/[-.]+$/, '');

  function semaforo(n) {
    let livres = n;
    const esperando = [];
    return {
      entrar() { if (livres > 0) { livres--; return Promise.resolve(); } return new Promise(r => esperando.push(r)); },
      sair() { const r = esperando.shift(); if (r) r(); else livres++; },
    };
  }

  // ---------- preparo (reduzir + comprimir) em paralelo ----------
  // Cada preparo segura a foto aberta (~50 MB para 12 MP): poucos de cada vez em celular com pouca memória.
  const memoria = navigator.deviceMemory || 4;
  const N_PREPARO = Math.max(1, Math.min(memoria <= 2 ? 1 : memoria <= 4 ? 2 : 3, (navigator.hardwareConcurrency || 2) - 1));
  const semPreparo = semaforo(N_PREPARO), semEnvio = semaforo(MAX_ENVIOS);
  const respostas = new Map();
  let workers = null, livres = [], seq = 0;

  function desligarWorkers() {
    (workers || []).forEach(w => w.terminate());
    workers = null; livres = [];
    respostas.forEach(r => r(null)); // quem estava esperando refaz na própria tela
    respostas.clear();
  }

  if (window.Worker && window.OffscreenCanvas && main.dataset.worker) {
    try {
      workers = Array.from({ length: N_PREPARO }, () => {
        const w = new Worker(main.dataset.worker);
        w.onmessage = e => { const r = respostas.get(e.data.id); if (r) { respostas.delete(e.data.id); r(e.data); } };
        w.onerror = desligarWorkers;
        return w;
      });
      livres = workers.slice();
    } catch (e) { workers = null; }
  }

  function desenharEm(bmp, lado) {
    const escala = Math.min(1, lado / Math.max(bmp.width, bmp.height));
    const c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(bmp.width * escala)); c.height = Math.max(1, Math.round(bmp.height * escala));
    c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
    return c;
  }

  // Sem Worker/OffscreenCanvas (navegador antigo): mesmo preparo, na própria tela
  async function prepararNaTela(arquivo) {
    let bmp;
    try { bmp = await createImageBitmap(arquivo, { imageOrientation: 'from-image' }); } catch (e) { return {}; }
    try {
      const previa = desenharEm(bmp, LADO_PREVIA);
      const maior = Math.max(bmp.width, bmp.height);
      if (!MAX_PX || (maior <= MAX_PX && arquivo.type === 'image/jpeg' && arquivo.size < 3 * 1024 * 1024)) return { previa };
      const c = desenharEm(bmp, MAX_PX);
      const blob = await new Promise(ok => c.toBlob(ok, 'image/jpeg', 0.85));
      c.width = c.height = 0; // devolve a memória do canvas já (no iPhone o limite total é baixo)
      return { previa, blob: blob && blob.size < arquivo.size ? blob : null };
    } catch (e) { return {}; } finally { bmp.close(); }
  }

  // Devolve { blob?: versão reduzida (sem ela, enviar o original), previa?: miniatura para a grade }
  async function preparar(arquivo) {
    const w = workers && livres.pop();
    if (!w) return prepararNaTela(arquivo);
    const id = ++seq;
    const r = await new Promise(ok => {
      respostas.set(id, ok);
      w.postMessage({ id, arquivo, maxPx: MAX_PX, ladoPrevia: LADO_PREVIA });
    });
    if (workers) livres.push(w);
    return r || prepararNaTela(arquivo);
  }

  function mostrarPrevia(item, fonte) {
    const c = item.li.querySelector('canvas');
    if (c && !item.removida) {
      c.width = fonte.width; c.height = fonte.height;
      c.getContext('2d').drawImage(fonte, 0, 0);
      c.classList.remove('sem-previa');
    }
    if (fonte.close) fonte.close(); else fonte.width = fonte.height = 0;
  }

  // ---------- tela ----------
  function atualizarBotoes() {
    const ok = !!normalizar(campoCarga.value);
    for (const [btn, input] of [[$('btn-camera'), camera], [$('btn-galeria'), galeria]]) {
      btn.setAttribute('aria-disabled', String(!ok));
      input.disabled = !ok;
    }
    dica.textContent = ok ? (travada ? 'Para trocar de carga, finalize ou descarte as fotos desta.'
                                     : `Pasta: ${normalizar(campoCarga.value)}`)
                          : 'Digite a carga antes de tirar as fotos.';
  }

  function travar(sim) {
    travada = sim;
    campoCarga.readOnly = sim;
    if (sim) campoCarga.value = normalizar(campoCarga.value);
    atualizarBotoes();
  }

  function avisar(texto, erro) {
    avisoLote.hidden = !texto;
    avisoLote.textContent = texto || '';
    avisoLote.className = erro ? 'aviso erro' : 'suave pequeno';
  }

  function resumo() {
    const total = fila.length;
    const ok = fila.filter(i => i.estado === 'ok').length, erros = fila.filter(i => i.estado === 'erro').length;
    const pend = total - ok - erros;
    statusEnvio.className = 'selo ' + (pend ? 'alerta' : erros ? 'erro' : 'ok');
    statusEnvio.textContent = pend ? `${ok} de ${total} prontas` : erros ? `${erros} com erro` : `${plural(ok, 'pronta', 'prontas')} ✓`;
    const pct = total ? Math.round(ok * 100 / total) : 0;
    barra.className = 'barra' + (pend ? '' : erros ? ' erro' : ' ok');
    barra.firstElementChild.style.width = pct + '%';
    barra.setAttribute('aria-valuenow', pct);
    btnFinalizar.disabled = finalizando || finalizarAoTerminar || !total;
    btnFinalizar.textContent = finalizando || (finalizarAoTerminar && !pend && orfas.size) ? 'Finalizando…'
      : finalizarAoTerminar && pend ? `Enviando ${ok} de ${total}… finaliza ao terminar`
      : `Finalizar carga · ${plural(total, 'foto', 'fotos')}`;
    btnDescartar.disabled = finalizando;
  }

  function desenhar(item) {
    if (item.removida) return;
    const li = item.li;
    li.className = 'item ' + item.estado;
    li.querySelector('.acao').hidden = item.estado !== 'erro';
    li.querySelector('.estado').textContent = {
      fila: 'Na fila', preparando: 'Preparando', enviando: item.progresso ? `${item.progresso}%` : 'Enviando',
      ok: 'Pronta ✓', erro: item.erro || 'Erro',
    }[item.estado];
    resumo();
  }

  function novoItem(dados, comImagem) {
    const li = document.createElement('li');
    const previa = document.createElement(comImagem ? 'img' : 'canvas');
    if (comImagem) { previa.alt = ''; previa.decoding = 'async'; previa.loading = 'lazy'; previa.src = comImagem; }
    else previa.className = 'sem-previa';
    const st = document.createElement('span'); st.className = 'estado';
    const remover = document.createElement('button');
    remover.type = 'button'; remover.className = 'remover'; remover.textContent = '✕'; remover.setAttribute('aria-label', 'Remover esta foto');
    const acao = document.createElement('button');
    acao.type = 'button'; acao.className = 'acao'; acao.textContent = 'Tentar de novo'; acao.hidden = true;
    li.append(previa, st, remover, acao);
    const item = Object.assign({ li, estado: 'fila' }, dados);
    remover.addEventListener('click', () => removerItem(item, remover));
    acao.addEventListener('click', () => { item.erro = ''; item.retentou = false; tratar(item); });
    fila.push(item);
    return item;
  }

  const chave = a => `${a.name}|${a.size}|${a.lastModified}`;

  function adicionar(arquivos) {
    if (!arquivos.length || finalizando) return;
    if (!travada) travar(true);
    $('carga-atual').textContent = campoCarga.value;
    envio.hidden = false;
    concluido.hidden = true;
    // Mesma foto escolhida duas vezes na galeria (acontece ao selecionar 40-50): entra uma vez só
    const ja = new Set(fila.map(i => i.chave));
    let repetidas = 0;
    const frag = document.createDocumentFragment();
    const novos = [];
    for (const arquivo of arquivos) {
      const k = chave(arquivo);
      if (arquivo.name && ja.has(k)) { repetidas++; continue; }
      ja.add(k);
      const item = novoItem({ arquivo, chave: k, carga: campoCarga.value });
      frag.prepend(item.li);
      novos.push(item);
    }
    grade.prepend(frag);
    avisar(repetidas ? `${plural(repetidas, 'foto repetida ignorada', 'fotos repetidas ignoradas')}.` : '');
    novos.forEach(tratar);
    resumo();
  }

  function enviarUm(item, blob) {
    return new Promise(resolve => {
      const fd = new FormData();
      fd.append('carga', item.carga);
      fd.append('foto', blob, (item.arquivo && item.arquivo.name) || 'foto.jpg');
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/fotos');
      xhr.setRequestHeader('X-CSRF', CSRF);
      xhr.timeout = 120000;
      let ultimo = 0;
      xhr.upload.onprogress = e => {
        if (!e.lengthComputable) return;
        const p = Math.round(e.loaded * 100 / e.total);
        if (p - ultimo >= 10 || p === 100) { ultimo = p; item.progresso = p; desenhar(item); } // não redesenha a cada pacote
      };
      xhr.onload = () => {
        let r = {};
        try { r = JSON.parse(xhr.responseText); } catch (e) { /* resposta não-JSON */ }
        if (xhr.status === 401) { location.href = '/entrar'; return; }
        item.semRede = false;
        if (xhr.status === 200) { item.estado = 'ok'; item.salva = r; }
        else { item.estado = 'erro'; item.erro = r.erro || `Erro ${xhr.status}`; }
        resolve();
      };
      xhr.onerror = xhr.ontimeout = () => { item.estado = 'erro'; item.semRede = true; item.erro = 'Sem conexão com o Wi-Fi'; resolve(); };
      xhr.send(fd);
    });
  }

  const apagarNoServidor = s => fetch(`/api/rascunho/${encodeURIComponent(s.carga)}/${encodeURIComponent(s.nome)}`,
    { method: 'DELETE', headers: { 'X-CSRF': CSRF } }).then(r => r.ok, () => false);

  // Uma foto, do começo ao fim: espera vaga para preparar, prepara, espera vaga para enviar, envia.
  async function tratar(item) {
    item.estado = 'fila'; desenhar(item);
    if (!item.blob) {
      await semPreparo.entrar();
      try {
        if (item.removida) return;
        item.estado = 'preparando'; desenhar(item);
        const r = await preparar(item.arquivo);
        if (r.previa) mostrarPrevia(item, r.previa);
        item.blob = r.blob || item.arquivo;
      } finally { semPreparo.sair(); }
    }
    await semEnvio.entrar();
    try {
      if (item.removida) return;
      item.estado = 'enviando'; item.progresso = 0; desenhar(item);
      await enviarUm(item, item.blob);
    } finally { semEnvio.sair(); }
    // Removida enquanto subia: o envio não é cancelado (o servidor poderia gravar sem a tela saber o nome);
    // deixa terminar e apaga em seguida.
    if (item.removida) {
      if (item.salva) await apagarNoServidor(item.salva);
      orfas.delete(item);
      if (finalizarAoTerminar) tentarFinalizar();
      return;
    }
    // Oscilação do Wi-Fi no meio de um lote: tenta mais uma vez sozinho antes de mostrar erro
    if (item.estado === 'erro' && item.semRede && !item.retentou) {
      item.retentou = true;
      await espera(2000);
      if (!item.removida) tratar(item);
      return;
    }
    if (item.estado === 'ok') { item.blob = null; item.arquivo = null; } // solta a foto da memória
    desenhar(item);
    if (finalizarAoTerminar) tentarFinalizar();
  }

  function tirarDaTela(item) {
    if (item.estado === 'enviando') orfas.add(item);
    item.removida = true;
    item.li.remove();
    const i = fila.indexOf(item);
    if (i >= 0) fila.splice(i, 1);
  }

  async function removerItem(item, botao) {
    if (finalizando) return;
    if (item.salva) { // já está no servidor: só sai da tela se o servidor confirmar (senão seria finalizada junto)
      botao.disabled = true;
      if (!(await apagarNoServidor(item.salva))) {
        botao.disabled = false;
        avisar('Não foi possível remover a foto. Verifique o Wi-Fi e tente de novo.', true);
        return;
      }
    }
    tirarDaTela(item);
    if (!fila.length) { limpar(); return; }
    resumo();
    if (finalizarAoTerminar) tentarFinalizar();
  }

  function limpar() {
    fila.slice().forEach(tirarDaTela);
    grade.replaceChildren();
    envio.hidden = true;
    finalizarAoTerminar = finalizando = false;
    avisar('');
    campoCarga.value = '';
    travar(false);
  }

  async function descartar() {
    const carga = campoCarga.value, n = fila.length;
    if (!confirm(`Descartar ${n === 1 ? 'a foto' : `as ${n} fotos`} desta carga? ${n === 1 ? 'Ela não será enviada' : 'Elas não serão enviadas'}.`)) return;
    btnDescartar.disabled = true;
    const tinhaNoServidor = fila.some(i => i.salva);
    fila.slice().forEach(tirarDaTela); // as que ainda estão subindo se apagam sozinhas ao terminar (ver tratar)
    const ok = await fetch(`/api/rascunho/${encodeURIComponent(carga)}`, { method: 'DELETE', headers: { 'X-CSRF': CSRF } })
      .then(r => r.ok, () => false);
    limpar();
    if (!ok && tinhaNoServidor) restaurar('Sem conexão: estas fotos ainda estão no servidor. Tente descartar de novo.');
    campoCarga.focus();
  }

  function tentarFinalizar() {
    const erros = fila.filter(i => i.estado === 'erro').length;
    // ainda subindo (ou uma foto removida ainda não saiu do servidor): finaliza ao terminar
    if (orfas.size || fila.some(i => i.estado !== 'ok' && i.estado !== 'erro')) { resumo(); return; }
    if (erros) {
      finalizarAoTerminar = false;
      avisar(`${plural(erros, 'foto com erro', 'fotos com erro')}. Toque em "Tentar de novo" ou remova para finalizar.`, true);
      resumo();
      return;
    }
    finalizar();
  }

  async function finalizar() {
    if (finalizando || !fila.length) return;
    finalizando = true; resumo();
    const carga = campoCarga.value;
    let r = null, corpo = {};
    try {
      r = await fetch(`/api/rascunho/${encodeURIComponent(carga)}/finalizar`, { method: 'POST', headers: { 'X-CSRF': CSRF } });
      corpo = await r.json().catch(() => ({}));
    } catch (e) { /* sem rede */ }
    if (r && r.status === 401) { location.href = '/entrar'; return; }
    if (!r || !r.ok) {
      finalizando = finalizarAoTerminar = false;
      avisar(corpo.erro || 'Sem conexão com o Wi-Fi. As fotos estão guardadas: toque em Finalizar de novo.', true);
      resumo();
      return;
    }
    limpar();
    concluido.textContent = `✓ ${plural(corpo.qtd, 'foto finalizada', 'fotos finalizadas')} na carga ${corpo.carga}.`;
    concluido.hidden = false;
    carregarHoje();
    restaurar(); // outra carga que tenha ficado sem finalizar
    campoCarga.focus();
  }

  // Fotos já no servidor e não finalizadas (página recarregada, celular bloqueou no meio): volta de onde parou
  async function restaurar(aviso) {
    let lista = [];
    try {
      const r = await fetch('/api/rascunho');
      if (r.status === 401) { location.href = '/entrar'; return; }
      lista = (await r.json()).rascunhos || [];
    } catch (e) { return; }
    if (fila.length || !lista.length) return;
    const { carga, fotos } = lista[0];
    campoCarga.value = carga;
    travar(true);
    $('carga-atual').textContent = carga;
    envio.hidden = false;
    const frag = document.createDocumentFragment();
    for (const nome of fotos) {
      const item = novoItem({ carga, estado: 'ok', salva: { carga, nome }, chave: `servidor|${nome}` },
                            `/rascunho/mini/${encodeURIComponent(carga)}/${encodeURIComponent(nome)}`);
      frag.prepend(item.li);
    }
    grade.prepend(frag);
    fila.forEach(desenhar);
    avisar(aviso || 'Estas fotos já tinham sido enviadas e ainda não foram finalizadas.', !!aviso);
  }

  async function carregarHoje() {
    const ul = $('hoje');
    try {
      const r = await fetch('/api/hoje');
      if (r.status === 401) { location.href = '/entrar'; return; }
      const { cargas } = await r.json();
      ul.replaceChildren(...(cargas.length ? cargas.map(c => {
        const li = document.createElement('li');
        const b = document.createElement('strong'); b.textContent = c.carga;
        const s = document.createElement('span'); s.className = 'suave';
        s.textContent = `${plural(c.qtd, 'foto', 'fotos')} · ${c.ultima}`;
        li.append(b, s);
        return li;
      }) : [Object.assign(document.createElement('li'), { className: 'suave', textContent: 'Nenhuma carga finalizada hoje ainda.' })]));
    } catch (e) {
      ul.replaceChildren(Object.assign(document.createElement('li'), { className: 'suave', textContent: 'Sem conexão. Toque em Atualizar.' }));
    }
  }

  campoCarga.addEventListener('input', atualizarBotoes);
  campoCarga.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); campoCarga.blur(); } });
  btnFinalizar.addEventListener('click', () => { finalizarAoTerminar = true; avisar(''); tentarFinalizar(); });
  btnDescartar.addEventListener('click', descartar);
  $('atualizar').addEventListener('click', carregarHoje);
  for (const input of [camera, galeria]) {
    input.addEventListener('change', () => { adicionar([...input.files]); input.value = ''; });
  }
  // Wi-Fi voltou: reenvia sozinho o que falhou por falta de conexão
  window.addEventListener('online', () => {
    fila.filter(i => i.estado === 'erro' && i.semRede).forEach(i => { i.erro = ''; i.retentou = false; tratar(i); });
  });
  window.addEventListener('beforeunload', e => {
    if (fila.some(i => i.estado !== 'ok' && i.estado !== 'erro')) { e.preventDefault(); e.returnValue = ''; }
  });

  atualizarBotoes();
  carregarHoje();
  restaurar();
})();
