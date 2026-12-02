"""Onde e como as fotos ficam guardadas.

Estrutura (pasta FOTOS_DIR, padrão dados\\fotos):
    FOTOS_DIR\\AAAA-MM-DD\\<CARGA>\\<CARGA>_HHMMSS_<COLABORADOR>_NN.jpg

Antes de o colaborador tocar em "Finalizar", as fotos ficam num rascunho por aparelho e carga, fora de
FOTOS_DIR (não aparecem na consulta nem na pasta compartilhada):
    RASCUNHOS_DIR\\<id do aparelho>\\<CARGA>\\<mesmo nome de arquivo>
Finalizar só move os arquivos (instantâneo): o envio de verdade acontece enquanto a pessoa ainda escolhe.

A pasta pode ser um caminho de rede (\\\\PC\\Fotos): o computador que guarda as fotos só precisa
compartilhar a pasta com a conta que roda o serviço. Nada de banco: a própria pasta é o registro.
"""
import errno
import os
import re
import shutil
import time
import unicodedata
from datetime import date, datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
RE_DATA = re.compile(r'^\d{4}-\d{2}-\d{2}$')
RE_ID = re.compile(r'^[0-9a-f]{16}$')  # id do aparelho (aparelhos.py)
RE_ARQUIVO = re.compile(r'^[A-Z0-9._-]{1,120}\.(jpg|png|webp|heic)$')
EXTENSOES = ('.jpg', '.png', '.webp', '.heic')
MAX_CARGA = 40
LADO_MINIATURA = 400  # px do lado maior; a grade da consulta mostra ~150 px (300 em tela retina)


class FotoInvalida(ValueError):
    pass


class SemEspaco(OSError):
    pass


def fotos_dir():
    pasta = os.environ.get('FOTOS_DIR', '').strip()
    p = Path(pasta) if pasta else BASE_DIR / 'dados' / 'fotos'
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


def max_mb():
    v = os.environ.get('FOTO_MAX_MB', '').strip()
    return max(1, min(int(v), 50)) if v.isdigit() else 15


def min_livre_mb():
    v = os.environ.get('DISCO_MIN_LIVRE_MB', '').strip()
    return int(v) if v.isdigit() else 1024


def normalizar(texto, limite=MAX_CARGA):
    """Nome seguro para pasta/arquivo: sem acento, maiúsculo, só A-Z 0-9 . _ -; espaços viram -."""
    t = unicodedata.normalize('NFKD', texto or '').encode('ascii', 'ignore').decode('ascii')
    t = re.sub(r'[^A-Za-z0-9._-]+', '-', t.strip().upper())
    t = re.sub(r'-{2,}', '-', t).strip('-.')
    return t[:limite].strip('-.')


def autor(aparelho):
    """Nome do aparelho como aparece no arquivo (sem _: o nome do arquivo é separado por _)."""
    return normalizar(aparelho, 20).replace('_', '-') or 'SEM-NOME'


def autor_do_arquivo(nome):
    partes = Path(nome).stem.rsplit('_', 3)  # CARGA_HHMMSS_APARELHO_NN
    return partes[2] if len(partes) == 4 else None


def tipo_imagem(cabeca):
    """Extensão a partir dos primeiros bytes (não confia no nome nem no content-type do celular)."""
    if cabeca[:3] == b'\xff\xd8\xff':
        return '.jpg'
    if cabeca[:8] == b'\x89PNG\r\n\x1a\n':
        return '.png'
    if cabeca[:4] == b'RIFF' and cabeca[8:12] == b'WEBP':
        return '.webp'
    if cabeca[4:8] == b'ftyp' and cabeca[8:12] in (b'heic', b'heix', b'mif1', b'msf1', b'hevc'):
        return '.heic'
    return None


def rascunhos_dir():
    """Fotos enviadas e ainda não finalizadas. Padrão: pasta irmã de FOTOS_DIR, no mesmo disco."""
    pasta = os.environ.get('RASCUNHOS_DIR', '').strip()
    if pasta:
        p = Path(pasta)
        return p if p.is_absolute() else BASE_DIR / p
    f = fotos_dir()
    return f.with_name(f.name + '-rascunhos')


def _pasta_rascunho(ap_id, carga):
    """Pasta do rascunho ou None se algum pedaço for inválido (impede ..\\ e afins)."""
    if not RE_ID.match(ap_id or '') or not carga or normalizar(carga) != carga:
        return None
    return rascunhos_dir() / ap_id / carga


def _mini_rascunho_dir(ap_id, carga):
    return miniaturas_dir() / '_rascunhos' / ap_id / carga


def salvar_rascunho(arquivo, carga, aparelho, ap_id, agora=None):
    """Grava a foto enviada (FileStorage) no rascunho do aparelho e devolve (carga, nome_arquivo)."""
    agora = agora or datetime.now()
    carga_n = normalizar(carga)
    pasta = _pasta_rascunho(ap_id, carga_n)
    if not pasta:
        raise FotoInvalida('Informe a carga.')

    dados = arquivo.stream.read(max_mb() * 1024 * 1024 + 1)
    if len(dados) > max_mb() * 1024 * 1024:
        raise FotoInvalida(f'Foto maior que {max_mb()} MB.')
    ext = tipo_imagem(dados[:16])
    if not ext:
        raise FotoInvalida('O arquivo não é uma foto (JPG, PNG, WEBP ou HEIC).')

    pasta.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(pasta).free < min_livre_mb() * 1024 * 1024:
        raise SemEspaco('Pouco espaço livre no servidor das fotos. Avise o TI.')

    base = f'{carga_n}_{agora.strftime("%H%M%S")}_{autor(aparelho)}'
    for n in range(1, 1000):
        nome = f'{base}_{n:02d}{ext}'
        try:
            with open(pasta / nome, 'xb') as f:  # 'x': nunca sobrescreve outra foto
                f.write(dados)
            return carga_n, nome
        except FileExistsError:
            continue
    raise FotoInvalida('Não foi possível dar nome à foto; tente de novo.')


def rascunho_caminho(ap_id, carga, nome):
    pasta = _pasta_rascunho(ap_id, carga)
    if not pasta or not RE_ARQUIVO.match(nome or ''):
        return None
    return pasta / nome


def remover_rascunho(ap_id, carga, nome=None):
    """Tira uma foto do rascunho (ou o rascunho inteiro, sem nome). Devolve quantas fotos saíram."""
    pasta = _pasta_rascunho(ap_id, carga)
    if not pasta or not pasta.is_dir():
        return 0
    if nome is None:
        n = len(_fotos_da_pasta(pasta))
        shutil.rmtree(pasta, ignore_errors=True)
        shutil.rmtree(_mini_rascunho_dir(ap_id, carga), ignore_errors=True)
        return n
    p = rascunho_caminho(ap_id, carga, nome)
    if not p or not p.is_file():
        return 0
    p.unlink()
    for resto in (lambda: (_mini_rascunho_dir(ap_id, carga) / (nome + '.jpg')).unlink(), pasta.rmdir):
        try:
            resto()  # miniatura em cache; pasta do rascunho se ficou vazia
        except OSError:
            pass
    return 1


def rascunhos(ap_id):
    """[{carga, fotos: [nome...]}] do aparelho, do rascunho mais recente para o mais antigo."""
    if not RE_ID.match(ap_id or ''):
        return []
    raiz = rascunhos_dir() / ap_id
    if not raiz.is_dir():
        return []
    lista = []
    for pasta in raiz.iterdir():
        if pasta.is_dir() and normalizar(pasta.name) == pasta.name:
            fotos = _fotos_da_pasta(pasta)
            if fotos:
                lista.append((max(f.stat().st_mtime for f in fotos), {'carga': pasta.name, 'fotos': [f.name for f in fotos]}))
    lista.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in lista]


def _renomear(origem, alvo):
    """Move sem nunca sobrescrever nem duplicar. FileExistsError se o alvo já existe."""
    for tentativa in range(60):
        try:
            os.rename(origem, alvo)  # mesmo disco: instantâneo; no Windows falha se o alvo já existe
            return
        except FileExistsError:
            raise
        except PermissionError:
            # Windows: arquivo aberto por outro pedido (miniatura sendo gerada ou servida). Solta em milissegundos;
            # copiar no lugar de esperar deixaria a foto duplicada (cópia no destino + original no rascunho).
            if tentativa == 59:
                raise
            time.sleep(0.05)
        except OSError as e:
            if e.errno != errno.EXDEV and getattr(e, 'winerror', None) != 17:
                raise
            # RASCUNHOS_DIR em outro disco: copia com nome provisório, só então assume o nome final e apaga a origem
            tmp = alvo.with_name(alvo.name + '.parcial')
            shutil.copy2(origem, tmp)
            try:
                os.rename(tmp, alvo)
                origem.unlink()
            except OSError:
                for resto in (tmp, alvo):
                    resto.unlink(missing_ok=True)
                raise
            return


def _mover_sem_sobrescrever(origem, destino):
    prefixo = origem.stem.rsplit('_', 1)[0]
    for k in range(0, 1000):
        nome = origem.name if k == 0 else f'{prefixo}_{k:02d}{origem.suffix}'
        alvo = destino / nome
        if alvo.exists():
            continue
        try:
            _renomear(origem, alvo)
        except FileExistsError:
            continue
        return nome
    raise FotoInvalida('Não foi possível dar nome à foto; tente de novo.')


def finalizar(ap_id, carga, agora=None):
    """Move o rascunho para FOTOS_DIR\\AAAA-MM-DD\\<CARGA>\\ (aí aparece na consulta). Devolve (data, [nomes]).

    Se falhar no meio, o que já foi movido fica finalizado e o resto continua no rascunho: finalizar de novo
    termina o serviço.
    """
    agora = agora or datetime.now()
    pasta = _pasta_rascunho(ap_id, carga)
    arquivos = _fotos_da_pasta(pasta) if pasta and pasta.is_dir() else []
    if not arquivos:
        raise FotoInvalida('Nenhuma foto para finalizar.')
    data = agora.strftime('%Y-%m-%d')
    destino = fotos_dir() / data / carga
    destino.mkdir(parents=True, exist_ok=True)
    nomes = [_mover_sem_sobrescrever(f, destino) for f in arquivos]
    shutil.rmtree(_mini_rascunho_dir(ap_id, carga), ignore_errors=True)
    try:
        pasta.rmdir()
    except OSError:
        pass
    return data, nomes


def limpar_rascunhos(dias=7):
    """Apaga rascunhos esquecidos (sem foto nova há `dias` dias). Devolve quantos rascunhos saíram."""
    raiz = rascunhos_dir()
    if not raiz.is_dir():
        return 0
    limite = datetime.now().timestamp() - dias * 86400
    n = 0
    for ap in raiz.iterdir():
        if not ap.is_dir() or not RE_ID.match(ap.name):
            continue
        for pasta in ap.iterdir():
            try:
                arquivos = [f for f in pasta.iterdir() if f.is_file()] if pasta.is_dir() else []
                if pasta.is_dir() and max((f.stat().st_mtime for f in arquivos), default=pasta.stat().st_mtime) < limite:
                    shutil.rmtree(pasta, ignore_errors=True)
                    shutil.rmtree(_mini_rascunho_dir(ap.name, pasta.name), ignore_errors=True)
                    n += 1
            except OSError:
                continue
    return n


def miniaturas_dir():
    """Cache das miniaturas (pode ser apagado a qualquer momento: elas são refeitas ao consultar)."""
    pasta = os.environ.get('MINIATURAS_DIR', '').strip()
    p = Path(pasta) if pasta else BASE_DIR / 'dados' / 'miniaturas'
    return p if p.is_absolute() else BASE_DIR / p


def _reduzir(origem, destino):
    """JPG pequeno de `origem` em `destino` (cache). None se não dá para reduzir (HEIC, arquivo corrompido)."""
    if not origem or not origem.is_file():
        return None
    try:
        if destino.stat().st_mtime >= origem.stat().st_mtime:
            return destino
    except OSError:
        pass
    try:
        from PIL import Image, ImageOps
        with Image.open(origem) as img:
            img.draft('RGB', (LADO_MINIATURA * 2, LADO_MINIATURA * 2))  # JPEG: decodifica já reduzido (rápido)
            img = ImageOps.exif_transpose(img).convert('RGB')
            img.thumbnail((LADO_MINIATURA, LADO_MINIATURA))
            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp = destino.with_name(f'{destino.name}.{os.getpid()}.{id(img)}.tmp')
            img.save(tmp, 'JPEG', quality=78, optimize=True)
        os.replace(tmp, destino)  # troca atômica: dois pedidos ao mesmo tempo não deixam arquivo pela metade
        return destino
    except Exception:  # noqa: BLE001 - qualquer falha de imagem cai na foto original
        return None


def miniatura(data, carga, nome):
    """Miniatura de uma foto finalizada, gerada na primeira vez. None = servir a foto original."""
    return _reduzir(caminho(data, carga, nome), miniaturas_dir() / (data or '_') / (carga or '_') / ((nome or '_') + '.jpg'))


def miniatura_rascunho(ap_id, carga, nome):
    return _reduzir(rascunho_caminho(ap_id, carga, nome), _mini_rascunho_dir(ap_id or '_', carga or '_') / ((nome or '_') + '.jpg'))


def caminho(data, carga, nome=None):
    """Caminho dentro de FOTOS_DIR ou None se algum pedaço for inválido (impede ..\\ e afins)."""
    if not RE_DATA.match(data or '') or normalizar(carga) != carga or not carga:
        return None
    p = fotos_dir() / data / carga
    if nome is not None:
        if not RE_ARQUIVO.match(nome or ''):
            return None
        p = p / nome
    return p


def _fotos_da_pasta(pasta):
    return sorted((f for f in pasta.iterdir() if f.is_file() and f.suffix.lower() in EXTENSOES),
                  key=lambda f: f.name)


def cargas_do_dia(data):
    """[{carga, fotos: [nome...], ultima: 'HH:MM', colaboradores: [...]}], da mais recente para a mais antiga."""
    if not RE_DATA.match(data or ''):
        return []
    pasta_dia = fotos_dir() / data
    if not pasta_dia.is_dir():
        return []
    cargas = []
    for pasta in pasta_dia.iterdir():
        if not pasta.is_dir():
            continue
        fotos = _fotos_da_pasta(pasta)
        if not fotos:
            continue
        ultima = max(f.stat().st_mtime for f in fotos)
        colabs = sorted({partes[2] for f in fotos if len(partes := f.stem.rsplit('_', 3)) == 4})
        cargas.append({'carga': pasta.name, 'fotos': [f.name for f in fotos],
                       'ultima': datetime.fromtimestamp(ultima).strftime('%H:%M'),
                       'colaboradores': colabs, '_ord': ultima})
    cargas.sort(key=lambda c: c['_ord'], reverse=True)
    for c in cargas:
        del c['_ord']
    return cargas


def dias_com_fotos(limite=60):
    raiz = fotos_dir()
    if not raiz.is_dir():
        return []
    dias = sorted((p.name for p in raiz.iterdir() if p.is_dir() and RE_DATA.match(p.name)), reverse=True)
    return dias[:limite]


def hoje():
    return date.today().strftime('%Y-%m-%d')
