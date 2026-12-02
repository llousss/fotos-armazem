"""FOTOS-ARMAZEM — fotos das cargas tiradas no celular, direto para a pasta do servidor.

O celular do armazém é pareado uma vez pelo TI (QR code, aparelhos.py) e depois não pede mais nada:
o colaborador abre o endereço (Wi-Fi da empresa), digita a carga e tira as fotos. Elas vão sozinhas
para FOTOS_DIR\\AAAA-MM-DD\\<CARGA>\\ (fotos.py). Sem cabo USB, sem app para instalar. A tela
"Consultar" mostra as fotos por dia e carga e baixa um .zip de cada carga.

Papéis: celular liberado (envia e consulta), computador liberado (só consulta) e TI (senha ADMIN_SENHA:
consulta e gerencia aparelhos).

Uso:
  python app.py          sobe o sistema (HOST 0.0.0.0, PORT 8000)
"""
import hmac
import logging
import os
import secrets
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import segno
from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, session,
                   url_for)
from markupsafe import Markup

import configuracao

BASE_DIR = Path(__file__).resolve().parent
ARQUIVOS_ENV = configuracao.carregar(BASE_DIR)

import aparelhos  # noqa: E402
import fotos  # noqa: E402

PORTA_PADRAO = 8000
MAX_FALHAS_IP, BLOQUEIO_IP = 5, timedelta(minutes=15)
HORAS_SESSAO_TI = 12
SENHA_TI_MIN = 10
ESPERA_SENHA_ERRADA = 1  # segundos; atrasa quem tenta adivinhar a senha do TI

log = logging.getLogger('fotos_armazem')


def _chave_secreta():
    """SECRET_KEY do .env; sem ela, uma gerada uma vez e guardada em dados\\secret_key."""
    chave = os.environ.get('SECRET_KEY', '').strip()
    if not chave:
        arq = aparelhos.dados_dir() / 'secret_key'
        try:
            chave = arq.read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            arq.parent.mkdir(parents=True, exist_ok=True)
            chave = secrets.token_urlsafe(48)
            arq.write_text(chave, encoding='utf-8')
    return chave


def _senha_ti():
    """Senha do TI; curta demais conta como não definida (a área do TI fica desligada)."""
    s = os.environ.get('ADMIN_SENHA', '').strip()
    return s if len(s) >= SENHA_TI_MIN else ''


app = Flask(__name__)
app.config.update(
    SECRET_KEY=_chave_secreta(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_NAME='fotos_armazem',
    PERMANENT_SESSION_LIFETIME=timedelta(days=400),  # celular pareado: renova a cada uso; quem corta é o TI
    MAX_CONTENT_LENGTH=(fotos.max_mb() + 1) * 1024 * 1024,
)


def _versao_static():
    arqs = [f.stat().st_mtime for f in (BASE_DIR / 'static').iterdir() if f.is_file()]
    return str(int(max(arqs, default=0)))


app.jinja_env.globals['versao_static'] = _versao_static()

_falhas = {}  # ip -> (falhas, bloqueado_ate)
_falhas_lock = threading.Lock()


@app.after_request
def cabecalhos(resp):
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Content-Security-Policy'] = ("default-src 'self'; img-src 'self' blob: data:; "
                                               "frame-ancestors 'none'; form-action 'self'; base-uri 'none'; "
                                               "object-src 'none'")
    if request.path.startswith(('/api/', '/aparelhos', '/parear', '/ti')):
        resp.headers['Cache-Control'] = 'no-store'
    return resp


def _csrf():
    if 'csrf' not in session:
        session['csrf'] = secrets.token_urlsafe(32)
    return session['csrf']


app.jinja_env.globals['csrf_token'] = _csrf


def _csrf_ok(valor):
    return bool(valor) and hmac.compare_digest(valor, session.get('csrf', ''))


# --- quem está acessando ---
def _aparelho():
    """Aparelho pareado e ainda ativo (confere no banco a cada pedido: revogar corta na hora)."""
    if 'aparelho' not in g:
        g.aparelho = aparelhos.obter(session.get('ap'))
        if g.aparelho and (g.aparelho['ultimo_uso'] or 0) < time.time() - 600:
            aparelhos.tocar(g.aparelho['id'])
    return g.aparelho


def _celular():
    """Aparelho que envia fotos (computador liberado só consulta)."""
    ap = _aparelho()
    return ap if ap and ap['tipo'] == aparelhos.CELULAR else None


def _assinatura_ti():
    """Muda quando a ADMIN_SENHA muda: trocar a senha derruba quem entrou com a antiga."""
    return hmac.new(app.config['SECRET_KEY'].encode(), _senha_ti().encode(), 'sha256').hexdigest()[:16]


def _ti():
    return (bool(_senha_ti()) and session.get('ti_ate', 0) > time.time()
            and session.get('ti_sig') == _assinatura_ti())


@app.context_processor
def _contexto():
    return {'aparelho': _aparelho(), 'celular': _celular(), 'ti': _ti()}


def _exigir(aparelho=True, ti=True, so_celular=False):
    """None se quem acessa tem um dos papéis aceitos; senão a resposta (401 na API, tela de entrada).

    so_celular: das rotas de envio; um computador liberado (ou o TI) cai na consulta."""
    if (aparelho and (_celular() if so_celular else _aparelho())) or (ti and _ti()):
        return None
    if request.path.startswith('/api/'):
        abort(401)
    if so_celular and (_aparelho() or _ti()):
        return redirect(url_for('consultar'))
    return redirect(url_for('entrar' if aparelho else 'entrar_ti'))


def _ip():
    return request.remote_addr or '?'


def _bloqueado(ip):
    with _falhas_lock:
        _n, ate = _falhas.get(ip, (0, None))
        return bool(ate and ate > datetime.now())


def _registrar_falha(ip):
    with _falhas_lock:
        falhas, ate = _falhas.get(ip, (0, None))
        if ate and ate <= datetime.now():
            falhas = 0
        falhas += 1
        _falhas[ip] = (falhas, datetime.now() + BLOQUEIO_IP if falhas >= MAX_FALHAS_IP else None)


def _url_publica():
    return os.environ.get('URL_PUBLICA', '').strip().rstrip('/')


def _quando(ts):
    return datetime.fromtimestamp(ts).strftime('%d/%m/%Y %H:%M') if ts else '—'


app.jinja_env.filters['quando'] = _quando

DIAS_SEM_USO = 30  # a tela Aparelhos destaca quem passou disso (celular perdido, PC trocado)


def _ha(ts):
    """Tempo desde ts em português ("há 3 dias"); '—' se nunca."""
    if not ts:
        return '—'
    s = max(0, int(time.time() - ts))
    if s < 3600:
        return 'agora há pouco' if s < 120 else f'há {s // 60} min'
    if s < 86400:
        return f'há {s // 3600} h'
    d = s // 86400
    if d == 1:
        return 'ontem'
    if d < 60:
        return f'há {d} dias'
    return f'há {d // 30} meses' if d < 730 else f'há {d // 365} anos'


app.jinja_env.filters['ha'] = _ha


# --- entrada ---
@app.get('/entrar')
def entrar():
    """Celular ainda não pareado: explica o que fazer (não há senha para o armazém)."""
    if _aparelho():
        return redirect(url_for('inicio'))
    return render_template('entrar.html')


@app.route('/ti', methods=['GET', 'POST'])
def entrar_ti():
    erro = None
    if _ti():
        return redirect(url_for('tela_aparelhos'))
    if request.method == 'POST':
        if not _csrf_ok(request.form.get('csrf')):
            erro = 'A página expirou. Tente de novo.'
        elif _bloqueado(_ip()):
            erro = 'Muitas tentativas erradas. Espere 15 minutos.'
        elif not _senha_ti() or not hmac.compare_digest(request.form.get('senha', '').encode(),
                                                        _senha_ti().encode()):
            _registrar_falha(_ip())
            time.sleep(ESPERA_SENHA_ERRADA)
            log.warning('Senha do TI errada (%s)', _ip())
            erro = 'Senha errada.'
        else:
            session['ti_ate'] = time.time() + HORAS_SESSAO_TI * 3600
            session['ti_sig'] = _assinatura_ti()
            session['csrf'] = secrets.token_urlsafe(32)
            log.info('TI entrou (%s)', _ip())
            return redirect(url_for('tela_aparelhos'))
    return render_template('ti.html', erro=erro, ligada=bool(_senha_ti()), senha_min=SENHA_TI_MIN)


@app.post('/sair')
def sair():
    if _csrf_ok(request.form.get('csrf')):
        session.pop('ti_ate', None)
        session.pop('ti_sig', None)
    return redirect(url_for('inicio'))


# --- liberação (o aparelho abre o link do convite) ---
def _vincular(ap):
    """Este navegador passa a ser o aparelho ap; quem estava logado como TI continua TI."""
    ti_ate, ti_sig = session.get('ti_ate'), session.get('ti_sig')
    session.clear()
    session.permanent = True  # o cookie dura (PERMANENT_SESSION_LIFETIME); a sessão do TI continua de 12 h
    session['ap'] = ap['id']
    if ti_ate:
        session['ti_ate'], session['ti_sig'] = ti_ate, ti_sig
    g.pop('aparelho', None)


@app.route('/parear/<token>', methods=['GET', 'POST'])
def parear(token):
    """GET só mostra a confirmação (leitores de QR podem pré-abrir o link); o POST consome o convite."""
    cv = aparelhos.convite(token)
    erro = None
    if request.method == 'POST' and cv:
        if not _csrf_ok(request.form.get('csrf')):
            erro = 'A página expirou. Toque de novo.'
        else:
            try:
                ap = aparelhos.usar_convite(token, _ip())
            except aparelhos.NomeInvalido as e:
                return render_template('parear.html', cv=None, erro=str(e)), 409
            if ap:
                _vincular(ap)
                log.info('Aparelho liberado: %s (%s, %s, %s)', ap['nome'], ap['tipo'], ap['id'], _ip())
                return redirect(url_for('inicio'))
            cv = None
    return render_template('parear.html', cv=cv, erro=erro), (200 if cv else 410)


# --- TI: aparelhos ---
def _tela_aparelhos(**extra):
    host = request.host.rsplit(':', 1)[0]
    limite = time.time() - DIAS_SEM_USO * 86400
    grupos = {'celulares': [], 'computadores': [], 'bloqueados': []}
    for a in aparelhos.listar():
        a['parado'] = bool(a['ativo']) and (a['ultimo_uso'] or a['criado_em']) < limite
        grupo = ('bloqueados' if not a['ativo'] else
                 'computadores' if a['tipo'] == aparelhos.COMPUTADOR else 'celulares')
        grupos[grupo].append(a)
    return render_template('aparelhos.html', grupos=grupos, dias_sem_uso=DIAS_SEM_USO, este=_aparelho(),
                           local=host in ('localhost', '127.0.0.1', '[::1]') and not _url_publica(),
                           minutos=aparelhos.VALIDADE_CONVITE // 60, **extra)


def _post_ti():
    """Resposta de erro (ou None se pode seguir) para os POST da tela Aparelhos."""
    if (r := _exigir(aparelho=False)):
        return r
    if not _csrf_ok(request.form.get('csrf')):
        abort(400)
    return None


@app.get('/aparelhos')
def tela_aparelhos():
    if (r := _exigir(aparelho=False)):
        return r
    return _tela_aparelhos()


@app.post('/aparelhos/convite')
def novo_convite():
    if (r := _post_ti()):
        return r
    nome = aparelhos.limpar_nome(request.form.get('nome', ''))
    tipo = request.form.get('tipo', aparelhos.CELULAR)
    if tipo not in aparelhos.TIPOS:
        abort(400)
    try:
        token = aparelhos.criar_convite(nome, tipo)
    except aparelhos.NomeInvalido as e:
        return _tela_aparelhos(erro=str(e), nome=nome, tipo=tipo), 400
    url = f'{_url_publica() or request.host_url.rstrip("/")}/parear/{token}'
    qr = None
    if tipo == aparelhos.CELULAR:
        # omitsize: sai com viewBox (sem width/height), para o CSS reduzir o QR inteiro em vez de cortar
        qr = Markup(segno.make(url, error='m').svg_inline(scale=6, border=4, dark='#000', light='#fff',
                                                          omitsize=True))
    log.info('Convite gerado: %s (%s, %s)', nome, tipo, _ip())
    return _tela_aparelhos(qr=qr, url=url, nome_convite=nome, tipo_convite=tipo)


@app.post('/aparelhos/este-computador')
def liberar_este_computador():
    """Libera o próprio navegador do TI como computador de consulta (continua liberado depois de sair da área do TI)."""
    if (r := _post_ti()):
        return r
    if (atual := _aparelho()):
        flash(f'Este navegador já está liberado como “{atual["nome"]}”.', 'erro')
        return redirect(url_for('tela_aparelhos'))
    try:
        ap = aparelhos.liberar_direto(request.form.get('nome', ''), aparelhos.COMPUTADOR, _ip())
    except aparelhos.NomeInvalido as e:
        flash(str(e), 'erro')
        return redirect(url_for('tela_aparelhos'))
    _vincular(ap)
    log.info('Computador liberado direto: %s (%s, %s)', ap['nome'], ap['id'], _ip())
    flash(f'Este computador foi liberado como “{ap["nome"]}”. Ao sair da área do TI ele continua consultando as fotos.',
          'ok')
    return redirect(url_for('tela_aparelhos'))


@app.post('/aparelhos/<ap_id>/revogar')
def revogar(ap_id):
    if (r := _post_ti()):
        return r
    if aparelhos.revogar(ap_id):
        log.info('Aparelho bloqueado: %s (%s)', ap_id, _ip())
        flash('Aparelho bloqueado. O acesso dele foi cortado na hora.', 'ok')
    return redirect(url_for('tela_aparelhos'))


@app.post('/aparelhos/<ap_id>/renomear')
def renomear(ap_id):
    if (r := _post_ti()):
        return r
    try:
        if aparelhos.renomear(ap_id, request.form.get('nome', '')):
            log.info('Aparelho renomeado: %s (%s)', ap_id, _ip())
            flash('Nome alterado. Vale para as próximas fotos.', 'ok')
    except aparelhos.NomeInvalido as e:
        flash(str(e), 'erro')
    return redirect(url_for('tela_aparelhos'))


@app.post('/aparelhos/<ap_id>/reativar')
def reativar(ap_id):
    if (r := _post_ti()):
        return r
    try:
        if aparelhos.reativar(ap_id):
            log.info('Aparelho reativado: %s (%s)', ap_id, _ip())
            flash('Aparelho reativado. Ele volta a funcionar sem precisar liberar de novo.', 'ok')
    except aparelhos.NomeInvalido as e:
        flash(str(e), 'erro')
    return redirect(url_for('tela_aparelhos'))


@app.post('/aparelhos/<ap_id>/excluir')
def excluir(ap_id):
    if (r := _post_ti()):
        return r
    if aparelhos.excluir(ap_id):
        log.info('Aparelho excluído da lista: %s (%s)', ap_id, _ip())
        flash('Aparelho excluído da lista.', 'ok')
    else:
        flash('Só dá para excluir um aparelho bloqueado.', 'erro')
    return redirect(url_for('tela_aparelhos'))


# --- telas ---
@app.get('/')
def inicio():
    if (r := _exigir(ti=False, so_celular=True)):
        return r
    return render_template('index.html', max_px=_max_px())


@app.get('/consultar')
def consultar():
    if (r := _exigir()):
        return r
    dias = fotos.dias_com_fotos()
    data = request.args.get('data', '') or (dias[0] if dias else fotos.hoje())
    if not fotos.RE_DATA.match(data):
        abort(404)
    if data not in dias:
        dias = sorted(set(dias) | {data}, reverse=True)
    busca = fotos.normalizar(request.args.get('carga', ''))
    cargas = [c for c in fotos.cargas_do_dia(data) if busca in c['carga']] if busca else fotos.cargas_do_dia(data)
    return render_template('consultar.html', data=data, dias=dias,
                           cargas=cargas, busca=busca, total=sum(len(c['fotos']) for c in cargas),
                           data_br=datetime.strptime(data, '%Y-%m-%d').strftime('%d/%m/%Y'))


@app.get('/foto/<data>/<carga>/<nome>')
def foto(data, carga, nome):
    if (r := _exigir()):
        return r
    p = fotos.caminho(data, carga, nome)
    if not p or not p.is_file():
        abort(404)
    resp = send_file(p, conditional=True, max_age=86400)
    resp.headers['Cache-Control'] = 'private, max-age=86400'
    return resp


@app.get('/mini/<data>/<carga>/<nome>')
def miniatura(data, carga, nome):
    """Foto reduzida para a grade da consulta (a original só é baixada ao abrir a foto)."""
    if (r := _exigir()):
        return r
    p = fotos.miniatura(data, carga, nome) or fotos.caminho(data, carga, nome)
    if not p or not p.is_file():
        abort(404)
    resp = send_file(p, conditional=True, max_age=2592000)
    resp.headers['Cache-Control'] = 'private, max-age=2592000'
    return resp


@app.get('/baixar/<data>/<carga>.zip')
def baixar(data, carga):
    if (r := _exigir()):
        return r
    pasta = fotos.caminho(data, carga)
    if not pasta or not pasta.is_dir():
        abort(404)
    buf = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)  # carga grande vai para o disco, não para a RAM
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as z:  # JPG já é comprimido
        for f in sorted(pasta.iterdir()):
            if f.is_file() and f.suffix.lower() in fotos.EXTENSOES:
                z.write(f, f.name)
    buf.seek(0)
    return send_file(buf, mimetype='application/zip', as_attachment=True, download_name=f'{carga}_{data}.zip')


# --- API do celular ---
# As fotos sobem para um rascunho do aparelho assim que são escolhidas (o colaborador não espera no fim),
# mas só entram em FOTOS_DIR, e portanto na consulta, quando ele toca em Finalizar. Até lá pode remover qualquer uma.
def _api(csrf=True):
    """Resposta de erro (ou None se pode seguir) para as rotas /api do aparelho."""
    if (r := _exigir(ti=False, so_celular=True)):
        return r
    if csrf and not _csrf_ok(request.headers.get('X-CSRF')):
        return jsonify(erro='A página expirou. Recarregue a página.'), 400
    return None


@app.get('/api/hoje')
def api_hoje():
    if (r := _api(csrf=False)):
        return r
    return jsonify(cargas=[{'carga': c['carga'], 'qtd': len(c['fotos']), 'ultima': c['ultima'],
                            'colaboradores': c['colaboradores']} for c in fotos.cargas_do_dia(fotos.hoje())])


@app.post('/api/fotos')
def api_enviar():
    if (r := _api()):
        return r
    arquivo = request.files.get('foto')
    if not arquivo:
        return jsonify(erro='Nenhuma foto recebida.'), 400
    ap = _celular()
    try:
        carga, nome = fotos.salvar_rascunho(arquivo, request.form.get('carga', ''), ap['nome'], ap['id'])
    except fotos.FotoInvalida as e:
        return jsonify(erro=str(e)), 400
    except fotos.SemEspaco as e:
        log.error('Sem espaço em %s', fotos.rascunhos_dir())
        return jsonify(erro=str(e)), 507
    except OSError:
        log.exception('Falha ao gravar foto em %s', fotos.rascunhos_dir())
        return jsonify(erro='Não foi possível gravar a foto no servidor. Avise o TI.'), 500
    return jsonify(carga=carga, nome=nome)


_ultima_limpeza = time.time()  # a primeira é feita ao iniciar (main)


def _limpeza_diaria():
    """Rascunhos esquecidos: o serviço fica meses no ar, então não dá para limpar só ao iniciar."""
    global _ultima_limpeza
    if time.time() - _ultima_limpeza > 86400:
        _ultima_limpeza = time.time()
        try:
            velhos = fotos.limpar_rascunhos()
        except OSError:
            log.exception('Falha ao limpar rascunhos esquecidos')
        else:
            if velhos:
                log.info('%s rascunhos esquecidos removidos', velhos)


@app.get('/api/rascunho')
def api_rascunhos():
    """Fotos já enviadas e ainda não finalizadas (a tela retoma daqui se a página for recarregada)."""
    if (r := _api(csrf=False)):
        return r
    _limpeza_diaria()
    return jsonify(rascunhos=fotos.rascunhos(_aparelho()['id']))


@app.get('/rascunho/mini/<carga>/<nome>')
def rascunho_mini(carga, nome):
    if (r := _exigir(ti=False, so_celular=True)):
        return r
    ap_id = _aparelho()['id']
    p = fotos.miniatura_rascunho(ap_id, carga, nome) or fotos.rascunho_caminho(ap_id, carga, nome)
    if not p or not p.is_file():
        abort(404)
    resp = send_file(p, conditional=True, max_age=3600)
    resp.headers['Cache-Control'] = 'private, max-age=3600'
    return resp


@app.delete('/api/rascunho/<carga>/<nome>')
def api_remover_foto(carga, nome):
    if (r := _api()):
        return r
    fotos.remover_rascunho(_aparelho()['id'], carga, nome)  # já não existe = removida: o resultado é o mesmo
    return jsonify(ok=True)


@app.delete('/api/rascunho/<carga>')
def api_descartar(carga):
    if (r := _api()):
        return r
    ap = _aparelho()
    n = fotos.remover_rascunho(ap['id'], carga)
    log.info('Rascunho descartado: %s (%s fotos) por %s', carga, n, ap['nome'])
    return jsonify(ok=True, qtd=n)


@app.post('/api/rascunho/<carga>/finalizar')
def api_finalizar(carga):
    if (r := _api()):
        return r
    ap = _aparelho()
    try:
        data, nomes = fotos.finalizar(ap['id'], carga)
    except fotos.FotoInvalida as e:
        return jsonify(erro=str(e)), 400
    except OSError:
        log.exception('Falha ao finalizar %s em %s', carga, fotos.fotos_dir())
        return jsonify(erro='Não foi possível finalizar agora. Toque em Finalizar de novo.'), 500
    log.info('Carga finalizada: %s/%s, %s fotos de %s', data, carga, len(nomes), ap['nome'])
    return jsonify(data=data, carga=carga, qtd=len(nomes))


@app.get('/saude')
def saude():
    return jsonify(ok=True, pasta_ok=fotos.fotos_dir().is_dir())


@app.errorhandler(413)
def grande_demais(_e):
    return jsonify(erro=f'Foto maior que {fotos.max_mb()} MB.'), 413


def _max_px():
    v = os.environ.get('FOTO_MAX_PX', '').strip()
    return int(v) if v.isdigit() else 2560


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for arq in ARQUIVOS_ENV:
        log.info('Configuração lida de %s', arq)
    pasta = fotos.fotos_dir()
    pasta.mkdir(parents=True, exist_ok=True)
    log.info('Fotos em %s', pasta)
    fotos.rascunhos_dir().mkdir(parents=True, exist_ok=True)
    velhos = fotos.limpar_rascunhos()
    log.info('Rascunhos em %s%s', fotos.rascunhos_dir(), f' ({velhos} esquecidos removidos)' if velhos else '')
    if not _senha_ti():
        log.warning('ADMIN_SENHA vazia ou com menos de %s caracteres: a área do TI (/ti) fica desligada. '
                    'Pareie os celulares com: python aparelhos.py parear "Nome"', SENHA_TI_MIN)
    from waitress import serve
    host = os.environ.get('HOST', '0.0.0.0')
    porta = int(os.environ.get('PORT', PORTA_PADRAO))
    log.info('FOTOS-ARMAZEM em http://%s:%s', host, porta)
    serve(app, host=host, port=porta, threads=8, ident=None)


if __name__ == '__main__':
    main()
