"""Aparelhos liberados e os convites de liberação (QR code / link de uso único).

Dois tipos: "celular" (envia e consulta fotos) e "computador" (só consulta). O TI gera um convite
(tela Aparelhos ou `python aparelhos.py parear "Celular Doca 1"`), o aparelho abre o link e confirma:
a partir daí fica reconhecido pelo cookie de sessão, sem senha. Bloquear corta o acesso na hora.
O convite vale 10 minutos e um uso só; no banco fica só o hash. O computador em que o TI está
logada também pode ser liberado direto, sem convite (liberar_direto).

SQLite em <DADOS_DIR>\\aparelhos.db (padrão dados\\). Versão do esquema em PRAGMA user_version.

Uso pela linha de comando (na pasta do sistema):
  python aparelhos.py listar
  python aparelhos.py parear "Celular Doca 1"
  python aparelhos.py parear --computador "PC Faturamento"
  python aparelhos.py revogar <id>
"""
import hashlib
import os
import secrets
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VALIDADE_CONVITE = 10 * 60
NOME_MIN, NOME_MAX = 2, 30
CELULAR, COMPUTADOR = 'celular', 'computador'
TIPOS = (CELULAR, COMPUTADOR)
VERSAO_ESQUEMA = 1
_ESQUEMA = """
CREATE TABLE IF NOT EXISTS aparelhos (
    id TEXT PRIMARY KEY, nome TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1,
    criado_em INTEGER NOT NULL, ip_pareamento TEXT, ultimo_uso INTEGER, revogado_em INTEGER,
    tipo TEXT NOT NULL DEFAULT 'celular');
CREATE TABLE IF NOT EXISTS convites (
    hash TEXT PRIMARY KEY, nome TEXT NOT NULL, criado_em INTEGER NOT NULL,
    expira_em INTEGER NOT NULL, usado INTEGER NOT NULL DEFAULT 0,
    tipo TEXT NOT NULL DEFAULT 'celular');
"""
_CAMPOS = 'id, nome, tipo, ativo, criado_em, ip_pareamento, ultimo_uso, revogado_em'
_NOME_EM_USO = 'Já existe um aparelho ativo com esse nome.'


class NomeInvalido(ValueError):
    pass


def dados_dir():
    pasta = os.environ.get('DADOS_DIR', '').strip()
    p = Path(pasta) if pasta else BASE_DIR / 'dados'
    return p if p.is_absolute() else BASE_DIR / p


def _con():
    pasta = dados_dir()
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / 'aparelhos.db'
    con = sqlite3.connect(arq, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(_ESQUEMA)  # barato (IF NOT EXISTS) e sobrevive a alguém apagar o .db com o serviço no ar
        if con.execute('PRAGMA user_version').fetchone()[0] < VERSAO_ESQUEMA:
            _migrar(con)
    except Exception:
        con.close()
        raise
    return con


def _migrar(con):
    """Leva um banco antigo à versão atual sem perder os aparelhos já liberados."""
    with con:
        con.execute('BEGIN IMMEDIATE')  # outro processo pode estar migrando ao mesmo tempo
        if con.execute('PRAGMA user_version').fetchone()[0] >= VERSAO_ESQUEMA:
            return
        for tabela in ('aparelhos', 'convites'):  # v1: tipo (todos os antigos eram celulares)
            colunas = {r['name'] for r in con.execute(f'PRAGMA table_info({tabela})')}
            if 'tipo' not in colunas:
                con.execute(f"ALTER TABLE {tabela} ADD COLUMN tipo TEXT NOT NULL DEFAULT 'celular'")
        con.execute(f'PRAGMA user_version = {VERSAO_ESQUEMA}')


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def limpar_nome(nome):
    return ' '.join((nome or '').split())[:NOME_MAX]


def _nome_valido(nome):
    nome = limpar_nome(nome)
    if len(nome) < NOME_MIN:
        raise NomeInvalido('Dê um nome ao aparelho (ex.: Celular Doca 1).')
    return nome


def _tipo_valido(tipo):
    if tipo not in TIPOS:
        raise ValueError(f'Tipo de aparelho inválido: {tipo!r}')
    return tipo


def _nome_em_uso(con, nome, exceto=''):
    return con.execute('SELECT 1 FROM aparelhos WHERE ativo = 1 AND lower(nome) = lower(?) AND id <> ?',
                       (nome, exceto)).fetchone() is not None


def criar_convite(nome, tipo=CELULAR):
    """Devolve o token (só existe aqui e no QR; o banco guarda o hash)."""
    nome, tipo = _nome_valido(nome), _tipo_valido(tipo)
    token = secrets.token_urlsafe(24)
    agora = int(time.time())
    with closing(_con()) as con, con:
        if _nome_em_uso(con, nome):
            raise NomeInvalido(_NOME_EM_USO)
        # convite novo com o mesmo nome invalida o anterior: nunca dois aparelhos ativos homônimos
        con.execute('DELETE FROM convites WHERE expira_em < ? OR (usado = 0 AND lower(nome) = lower(?))',
                    (agora - 86400, nome))
        con.execute('INSERT INTO convites (hash, nome, tipo, criado_em, expira_em) VALUES (?, ?, ?, ?, ?)',
                    (_hash(token), nome, tipo, agora, agora + VALIDADE_CONVITE))
    return token


def convite(token):
    """{nome, tipo} do convite, ou None se não existe, já foi usado ou venceu."""
    with closing(_con()) as con:
        r = con.execute('SELECT nome, tipo FROM convites WHERE hash = ? AND usado = 0 AND expira_em > ?',
                        (_hash(token or ''), int(time.time()))).fetchone()
    return dict(r) if r else None


def _inserir(con, nome, tipo, ip, agora):
    ap_id = secrets.token_hex(8)
    con.execute('INSERT INTO aparelhos (id, nome, tipo, criado_em, ip_pareamento, ultimo_uso) '
                'VALUES (?, ?, ?, ?, ?, ?)', (ap_id, nome, tipo, agora, ip, agora))
    return {'id': ap_id, 'nome': nome, 'tipo': tipo}


def usar_convite(token, ip=''):
    """Consome o convite (uma vez só) e cria o aparelho. Devolve {id, nome, tipo} ou None.

    NomeInvalido se, depois do convite, outro aparelho ativo ficou com o mesmo nome (renomeado ou
    reativado): o convite é consumido assim mesmo, e o TI gera outro com um nome livre."""
    agora = int(time.time())
    with closing(_con()) as con:
        with con:
            con.execute('BEGIN IMMEDIATE')
            r = con.execute('SELECT nome, tipo FROM convites WHERE hash = ? AND usado = 0 AND expira_em > ?',
                            (_hash(token or ''), agora)).fetchone()
            if not r:
                return None
            con.execute('UPDATE convites SET usado = 1 WHERE hash = ?', (_hash(token),))
            if not _nome_em_uso(con, r['nome']):
                return _inserir(con, r['nome'], r['tipo'], ip, agora)
    raise NomeInvalido(f'Já existe um aparelho ativo chamado “{r["nome"]}”. Peça ao TI um convite novo.')


def liberar_direto(nome, tipo=COMPUTADOR, ip=''):
    """Cria o aparelho sem convite (o navegador em que o TI está logado). Devolve {id, nome, tipo}."""
    nome, tipo = _nome_valido(nome), _tipo_valido(tipo)
    with closing(_con()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        if _nome_em_uso(con, nome):
            raise NomeInvalido(_NOME_EM_USO)
        return _inserir(con, nome, tipo, ip, int(time.time()))


def obter(ap_id):
    """Aparelho ativo ou None."""
    if not ap_id:
        return None
    with closing(_con()) as con:
        r = con.execute('SELECT id, nome, tipo, ultimo_uso FROM aparelhos WHERE id = ? AND ativo = 1',
                        (ap_id,)).fetchone()
    return dict(r) if r else None


def tocar(ap_id):
    with closing(_con()) as con, con:
        con.execute('UPDATE aparelhos SET ultimo_uso = ? WHERE id = ?', (int(time.time()), ap_id))


def listar():
    with closing(_con()) as con:
        return [dict(r) for r in con.execute(
            f'SELECT {_CAMPOS} FROM aparelhos ORDER BY ativo DESC, nome COLLATE NOCASE')]


def revogar(ap_id):
    with closing(_con()) as con, con:
        cur = con.execute('UPDATE aparelhos SET ativo = 0, revogado_em = ? WHERE id = ? AND ativo = 1',
                          (int(time.time()), ap_id))
        return cur.rowcount == 1


def renomear(ap_id, nome):
    """Troca o nome (vale para as próximas fotos). False se o aparelho não existe; NomeInvalido se o nome
    é curto ou já é de outro aparelho ativo."""
    nome = _nome_valido(nome)
    with closing(_con()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        if _nome_em_uso(con, nome, exceto=ap_id):
            raise NomeInvalido(_NOME_EM_USO)
        return con.execute('UPDATE aparelhos SET nome = ? WHERE id = ?', (nome, ap_id)).rowcount == 1


def reativar(ap_id):
    """Desfaz o bloqueio. False se não existe ou não está bloqueado; NomeInvalido se outro aparelho ativo
    ficou com o mesmo nome nesse meio-tempo."""
    with closing(_con()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        r = con.execute('SELECT nome FROM aparelhos WHERE id = ? AND ativo = 0', (ap_id,)).fetchone()
        if not r:
            return False
        if _nome_em_uso(con, r['nome'], exceto=ap_id):
            raise NomeInvalido(f'Já existe outro aparelho ativo chamado “{r["nome"]}”. '
                               'Renomeie um dos dois antes de reativar.')
        con.execute('UPDATE aparelhos SET ativo = 1, revogado_em = NULL WHERE id = ?', (ap_id,))
        return True


def excluir(ap_id):
    """Tira da lista um aparelho bloqueado (um ativo precisa ser bloqueado antes)."""
    with closing(_con()) as con, con:
        return con.execute('DELETE FROM aparelhos WHERE id = ? AND ativo = 0', (ap_id,)).rowcount == 1


def _url_cli():
    base = os.environ.get('URL_PUBLICA', '').strip().rstrip('/')
    if base:
        return base
    import socket
    with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as s:
        try:
            s.connect(('10.255.255.255', 1))  # não envia nada; só descobre o IP da placa de rede
            ip = s.getsockname()[0]
        except OSError:
            ip = '127.0.0.1'
    return f"http://{ip}:{os.environ.get('PORT', '8000')}"


def main(args):
    import configuracao
    configuracao.carregar(BASE_DIR)
    if args[:1] == ['listar']:
        from datetime import datetime
        for a in listar():
            uso = datetime.fromtimestamp(a['ultimo_uso']).strftime('%d/%m/%Y %H:%M') if a['ultimo_uso'] else 'nunca'
            print(f"{a['id']}  {'ativo    ' if a['ativo'] else 'bloqueado'}  {a['tipo']:<10}  "
                  f"último uso {uso:<16}  {a['nome']}")
    elif args[:1] == ['parear'] and len(args) in (2, 3):
        opcoes = [a for a in args[1:] if a.startswith('--')]
        nomes = [a for a in args[1:] if not a.startswith('--')]
        if len(nomes) != 1 or any(o != '--computador' for o in opcoes):
            sys.exit(__doc__)
        tipo = COMPUTADOR if opcoes else CELULAR
        try:
            token = criar_convite(nomes[0], tipo)
        except NomeInvalido as e:
            sys.exit(str(e))
        url = f'{_url_cli()}/parear/{token}'
        if tipo == CELULAR:
            import segno
            segno.make(url, error='m').terminal(compact=True)
            print(f'\nLeia o QR com o celular (no Wi-Fi da empresa) ou abra:\n{url}\nVale 10 minutos, um uso só.')
        else:
            print(f'Abra no navegador do computador (rede da empresa):\n{url}\nVale 10 minutos, um uso só.')
    elif args[:1] == ['revogar'] and len(args) == 2:
        print('Bloqueado.' if revogar(args[1]) else 'Aparelho não encontrado ou já bloqueado.')
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
