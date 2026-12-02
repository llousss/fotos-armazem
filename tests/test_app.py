import io
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

JPG = b'\xff\xd8\xff\xe0' + b'0' * 200
PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 200
SENHA_TI = 'senha-de-teste-123'


@pytest.fixture
def modulo(tmp_path, monkeypatch):
    monkeypatch.setenv('FOTOS_DIR', str(tmp_path / 'fotos'))
    monkeypatch.setenv('DADOS_DIR', str(tmp_path / 'dados'))
    monkeypatch.setenv('MINIATURAS_DIR', str(tmp_path / 'mini'))
    monkeypatch.delenv('RASCUNHOS_DIR', raising=False)  # padrão: <FOTOS_DIR>-rascunhos
    monkeypatch.setenv('ADMIN_SENHA', SENHA_TI)
    monkeypatch.setenv('SECRET_KEY', 'teste')
    monkeypatch.setenv('DISCO_MIN_LIVRE_MB', '0')
    monkeypatch.delenv('URL_PUBLICA', raising=False)
    import app as m
    m.app.config['TESTING'] = True
    m._falhas.clear()
    monkeypatch.setattr(m, 'ESPERA_SENHA_ERRADA', 0)
    return m


@pytest.fixture
def cliente(modulo):
    return modulo.app.test_client()


def _csrf(c, url='/entrar'):
    html = c.get(url).get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def _parear(c, nome='Doca 1'):
    import aparelhos
    token = aparelhos.criar_convite(nome)
    r = c.post(f'/parear/{token}', data={'csrf': _csrf(c, f'/parear/{token}')})
    assert r.status_code == 302
    return token


def _entrar_ti(c, senha=SENHA_TI):
    return c.post('/ti', data={'senha': senha, 'csrf': _csrf(c, '/ti')})


def _enviar(c, conteudo=JPG, carga='carga 123', csrf=None):
    csrf = csrf or _csrf(c, '/')
    return c.post('/api/fotos', data={'carga': carga, 'foto': (io.BytesIO(conteudo), 'x.jpg')},
                  headers={'X-CSRF': csrf}, content_type='multipart/form-data')


def _finalizar(c, carga='CARGA-123', csrf=None):
    return c.post(f'/api/rascunho/{carga}/finalizar', headers={'X-CSRF': csrf or _csrf(c, '/')})


def _rascunho(tmp_path, carga='CARGA-123'):
    """Arquivos do único rascunho dessa carga (qualquer aparelho)."""
    return sorted((tmp_path / 'fotos-rascunhos').glob(f'*/{carga}/*'))


def test_sem_pareamento_nao_entra(cliente):
    assert cliente.get('/').status_code == 302
    assert cliente.get('/consultar').status_code == 302
    assert cliente.get('/aparelhos').status_code == 302
    assert cliente.post('/api/fotos').status_code == 401
    assert cliente.get('/api/hoje').status_code == 401


def test_convite_vale_uma_vez_e_get_nao_consome(modulo, cliente):
    import aparelhos
    token = aparelhos.criar_convite('Doca 1')
    assert cliente.get(f'/parear/{token}').status_code == 200  # leitor de QR pré-abrindo o link
    assert cliente.post(f'/parear/{token}', data={'csrf': 'errado'}).status_code == 200
    assert cliente.get('/').status_code == 302  # sem CSRF não pareou
    assert cliente.post(f'/parear/{token}', data={'csrf': _csrf(cliente, f'/parear/{token}')}).status_code == 302
    assert cliente.get('/').status_code == 200
    outro = modulo.app.test_client()
    assert outro.get(f'/parear/{token}').status_code == 410
    assert outro.post(f'/parear/{token}', data={'csrf': _csrf(outro)}).status_code == 410
    assert outro.get('/').status_code == 302
    assert outro.get('/parear/inventado').status_code == 410


def test_convite_vencido(cliente, monkeypatch):
    import aparelhos
    token = aparelhos.criar_convite('Doca 1')
    agora = aparelhos.time.time()
    monkeypatch.setattr(aparelhos.time, 'time', lambda: agora + aparelhos.VALIDADE_CONVITE + 1)
    assert cliente.get(f'/parear/{token}').status_code == 410
    assert aparelhos.usar_convite(token) is None


def test_nome_de_aparelho(cliente):
    import aparelhos
    with pytest.raises(aparelhos.NomeInvalido):
        aparelhos.criar_convite(' ')
    _parear(cliente)
    with pytest.raises(aparelhos.NomeInvalido):
        aparelhos.criar_convite('doca 1')


def test_convite_novo_invalida_o_anterior_de_mesmo_nome(cliente):
    import aparelhos
    velho, novo = aparelhos.criar_convite('Doca 9'), aparelhos.criar_convite('doca 9')
    assert aparelhos.usar_convite(velho) is None
    assert aparelhos.usar_convite(novo)


def test_trocar_senha_do_ti_derruba_sessao(cliente, monkeypatch):
    _entrar_ti(cliente)
    assert cliente.get('/aparelhos').status_code == 200
    monkeypatch.setenv('ADMIN_SENHA', 'outra-senha-bem-longa')
    assert cliente.get('/aparelhos').status_code == 302


def test_revogar_corta_na_hora(cliente):
    import aparelhos
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    assert _enviar(cliente, csrf=csrf).status_code == 200
    assert aparelhos.revogar(aparelhos.listar()[0]['id'])
    assert _enviar(cliente, csrf=csrf).status_code == 401
    assert cliente.get('/consultar').status_code == 302


def test_ti_senha_errada_bloqueia_e_certa_entra(modulo, cliente):
    assert 'Senha errada' in _entrar_ti(cliente, 'x').get_data(as_text=True)
    assert cliente.get('/aparelhos').status_code == 302
    assert _entrar_ti(cliente).status_code == 302
    assert cliente.get('/aparelhos').status_code == 200
    assert cliente.get('/consultar').status_code == 200
    assert cliente.get('/api/hoje').status_code == 401  # TI não envia fotos
    outro = modulo.app.test_client()
    for _ in range(modulo.MAX_FALHAS_IP):
        _entrar_ti(outro, 'x')
    assert 'Muitas tentativas' in _entrar_ti(outro).get_data(as_text=True)


def test_ti_desligada_sem_senha(cliente, monkeypatch):
    monkeypatch.setenv('ADMIN_SENHA', 'curta')
    assert 'desligada' in cliente.get('/ti').get_data(as_text=True)
    assert _entrar_ti(cliente, 'curta').status_code == 200
    assert cliente.get('/aparelhos').status_code == 302


def test_ti_gera_qr_e_bloqueia(cliente):
    _entrar_ti(cliente)
    csrf = _csrf(cliente, '/aparelhos')
    assert cliente.post('/aparelhos/convite', data={'nome': 'Doca 2'}).status_code == 400  # sem CSRF
    r = cliente.post('/aparelhos/convite', data={'nome': 'Doca 2', 'csrf': csrf})
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and '<svg' in html
    assert re.search(r'<svg viewBox="0 0 \d+ \d+"', html)  # sem viewBox o CSS corta o QR e a câmera não lê
    token = re.search(r'/parear/([\w-]+)', html).group(1)
    assert cliente.post(f'/parear/{token}', data={'csrf': csrf}).status_code == 302
    html = cliente.get('/aparelhos').get_data(as_text=True)  # continua TI depois de parear
    ap_id = re.search(r'/aparelhos/(\w+)/revogar', html).group(1)
    csrf = _csrf(cliente, '/aparelhos')
    assert cliente.post(f'/aparelhos/{ap_id}/revogar', data={'csrf': csrf}).status_code == 302
    assert 'Bloqueado agora há pouco' in cliente.get('/aparelhos').get_data(as_text=True)


def test_aparelho_nao_acessa_area_do_ti(cliente):
    _parear(cliente)
    assert cliente.get('/aparelhos').status_code == 302
    assert cliente.post('/aparelhos/convite', data={'nome': 'X1', 'csrf': _csrf(cliente, '/')}).status_code == 302


def test_foto_fica_no_rascunho_ate_finalizar(cliente, tmp_path):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    j = _enviar(cliente, csrf=csrf).get_json()
    assert j['carga'] == 'CARGA-123' and re.match(r'^CARGA-123_\d{6}_DOCA-1_01\.jpg$', j['nome'])
    j2 = _enviar(cliente, csrf=csrf).get_json()  # mesma hora: não sobrescreve
    assert j2['nome'] != j['nome']
    # ainda não é uma foto da carga: fora de FOTOS_DIR, da consulta e do "enviadas hoje"
    assert not (tmp_path / 'fotos').exists() or not any((tmp_path / 'fotos').rglob('*.jpg'))
    assert cliente.get('/api/hoje').get_json()['cargas'] == []
    assert 'CARGA-123' not in cliente.get('/consultar').get_data(as_text=True)
    assert cliente.get('/api/rascunho').get_json()['rascunhos'] == [
        {'carga': 'CARGA-123', 'fotos': sorted([j['nome'], j2['nome']])}]

    r = _finalizar(cliente, csrf=csrf).get_json()
    assert r['qtd'] == 2 and r['carga'] == 'CARGA-123'
    pasta = tmp_path / 'fotos' / r['data'] / 'CARGA-123'
    assert sorted(f.name for f in pasta.iterdir()) == sorted([j['nome'], j2['nome']])
    assert (pasta / j['nome']).read_bytes() == JPG
    hoje = cliente.get('/api/hoje').get_json()['cargas']
    assert hoje[0]['carga'] == 'CARGA-123' and hoje[0]['qtd'] == 2
    assert cliente.get('/api/rascunho').get_json()['rascunhos'] == []
    assert _rascunho(tmp_path) == []
    assert _finalizar(cliente, csrf=csrf).status_code == 400  # nada para finalizar


def test_remover_do_rascunho_e_descartar(cliente, tmp_path):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    nomes = [_enviar(cliente, PNG, csrf=csrf).get_json()['nome'] for _ in range(30)]
    assert len(set(nomes)) == 30
    assert cliente.delete(f'/api/rascunho/CARGA-123/{nomes[0]}').status_code == 400  # sem CSRF
    assert cliente.delete(f'/api/rascunho/CARGA-123/{nomes[0]}', headers={'X-CSRF': csrf}).status_code == 200
    assert cliente.delete(f'/api/rascunho/CARGA-123/{nomes[0]}', headers={'X-CSRF': csrf}).status_code == 200  # repetir não quebra
    assert len(_rascunho(tmp_path)) == 29
    assert _finalizar(cliente, csrf=csrf).get_json()['qtd'] == 29

    _enviar(cliente, csrf=csrf, carga='outra')
    assert cliente.delete('/api/rascunho/OUTRA', headers={'X-CSRF': csrf}).get_json()['qtd'] == 1
    assert _rascunho(tmp_path, 'OUTRA') == []
    assert _finalizar(cliente, 'OUTRA', csrf).status_code == 400


def test_rascunho_e_de_cada_aparelho(modulo, cliente, tmp_path):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    nome = _enviar(cliente, csrf=csrf).get_json()['nome']
    outro = modulo.app.test_client()
    _parear(outro, 'Doca 2')
    csrf2 = _csrf(outro, '/')
    assert outro.get('/api/rascunho').get_json()['rascunhos'] == []
    assert outro.get(f'/rascunho/mini/CARGA-123/{nome}').status_code == 404
    outro.delete(f'/api/rascunho/CARGA-123/{nome}', headers={'X-CSRF': csrf2})
    outro.delete('/api/rascunho/CARGA-123', headers={'X-CSRF': csrf2})
    assert _finalizar(outro, csrf=csrf2).status_code == 400
    assert len(_rascunho(tmp_path)) == 1  # o rascunho do primeiro aparelho continua intacto
    assert _finalizar(cliente, csrf=csrf).get_json()['qtd'] == 1


def test_finalizar_duas_vezes_a_mesma_carga_nao_sobrescreve(cliente, tmp_path, monkeypatch):
    import fotos
    from datetime import datetime
    fixo = datetime(2026, 11, 10, 9, 0, 0)
    real = fotos.salvar_rascunho
    monkeypatch.setattr(fotos, 'salvar_rascunho', lambda a, c, ap, i: real(a, c, ap, i, agora=fixo))  # mesmo nome de arquivo
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    n1 = _enviar(cliente, JPG, csrf=csrf).get_json()['nome']
    d = _finalizar(cliente, csrf=csrf).get_json()['data']
    n2 = _enviar(cliente, PNG, csrf=csrf).get_json()['nome']
    assert n1.rsplit('.', 1)[0] == n2.rsplit('.', 1)[0].replace('.png', '')  # mesma base, extensões diferentes
    n3 = _enviar(cliente, JPG, csrf=csrf).get_json()['nome']
    assert n3 == n1  # o rascunho estava vazio de novo: o nome se repete
    assert _finalizar(cliente, csrf=csrf).get_json()['qtd'] == 2
    pasta = tmp_path / 'fotos' / d / 'CARGA-123'
    assert len(list(pasta.iterdir())) == 3 and (pasta / n1).read_bytes() == JPG


def test_finalizar_espera_arquivo_em_uso_e_nao_duplica(cliente, tmp_path):
    """No Windows, uma miniatura sendo gerada mantém a foto aberta e o renomear falha por um instante."""
    import threading
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    for _ in range(3):
        _enviar(cliente, csrf=csrf)
    aberto = open(_rascunho(tmp_path)[0], 'rb')
    threading.Timer(0.4, aberto.close).start()
    r = _finalizar(cliente, csrf=csrf)
    assert r.status_code == 200 and r.get_json()['qtd'] == 3
    assert len(list((tmp_path / 'fotos').rglob('*.jpg'))) == 3 and _rascunho(tmp_path) == []


def test_caminhos_invalidos_no_rascunho(cliente, tmp_path):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    _enviar(cliente, csrf=csrf)
    (tmp_path / 'fotos-rascunhos' / 'segredo.jpg').write_bytes(JPG)
    for url in ('/api/rascunho/..', '/api/rascunho/..%5C..', '/api/rascunho/carga 123'):
        r = cliente.delete(url, headers={'X-CSRF': csrf})
        assert r.status_code in (200, 404, 405) and (r.status_code != 200 or r.get_json().get('qtd') == 0), url
    cliente.delete('/api/rascunho/CARGA-123/..%5C..%5Csegredo.jpg', headers={'X-CSRF': csrf})
    assert cliente.get('/rascunho/mini/CARGA-123/..%5C..%5Csegredo.jpg').status_code == 404
    assert (tmp_path / 'fotos-rascunhos' / 'segredo.jpg').is_file() and len(_rascunho(tmp_path)) == 1


def test_rascunhos_esquecidos_sao_limpos(cliente, tmp_path):
    import os
    import time
    import fotos
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    _enviar(cliente, csrf=csrf, carga='velha')
    _enviar(cliente, csrf=csrf, carga='nova')
    velho = time.time() - 8 * 86400
    for f in _rascunho(tmp_path, 'VELHA'):
        os.utime(f, (velho, velho))
    import app as m
    assert len(cliente.get('/api/rascunho').get_json()['rascunhos']) == 2  # limpeza do dia já feita: nada sai
    m._ultima_limpeza = time.time() - 90000
    assert [r['carga'] for r in cliente.get('/api/rascunho').get_json()['rascunhos']] == ['NOVA']  # limpa ao abrir a tela
    assert fotos.limpar_rascunhos() == 0
    assert _rascunho(tmp_path, 'VELHA') == [] and len(_rascunho(tmp_path, 'NOVA')) == 1


def test_miniaturas(cliente, tmp_path):
    from PIL import Image
    buf = io.BytesIO()
    Image.effect_noise((2000, 1500), 60).convert('RGB').save(buf, 'JPEG', quality=90)
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    nome = _enviar(cliente, buf.getvalue(), csrf=csrf).get_json()['nome']
    r = cliente.get(f'/rascunho/mini/CARGA-123/{nome}')  # a tela usa ao retomar um rascunho
    assert r.status_code == 200 and len(r.data) < len(buf.getvalue()) / 10
    r.close()
    data = _finalizar(cliente, csrf=csrf).get_json()['data']
    assert not (tmp_path / 'mini' / '_rascunhos').exists() or not any((tmp_path / 'mini' / '_rascunhos').rglob('*.jpg'))
    r = cliente.get(f'/mini/{data}/CARGA-123/{nome}')
    assert r.status_code == 200 and max(Image.open(io.BytesIO(r.data)).size) == 400
    r.close()
    assert f'/mini/{data}/CARGA-123/{nome}' in cliente.get(f'/consultar?data={data}').get_data(as_text=True)


def test_miniatura_de_arquivo_que_nao_abre_devolve_o_original(cliente):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    nome = _enviar(cliente, csrf=csrf).get_json()['nome']  # JPG só com o cabeçalho: o Pillow não abre
    assert cliente.get(f'/rascunho/mini/CARGA-123/{nome}').data == JPG
    data = _finalizar(cliente, csrf=csrf).get_json()['data']
    assert cliente.get(f'/mini/{data}/CARGA-123/{nome}').data == JPG
    assert cliente.get('/mini/2026-01-01/X/..%5Capp.py').status_code == 404


def test_recusa_arquivo_que_nao_e_foto(cliente):
    _parear(cliente)
    r = _enviar(cliente, conteudo=b'MZ\x90\x00 executavel')
    assert r.status_code == 400


def test_recusa_sem_carga_e_sem_csrf(cliente):
    _parear(cliente)
    assert _enviar(cliente, carga='  ../  ').status_code == 400
    assert _enviar(cliente, csrf='errado').status_code == 400
    assert _finalizar(cliente, csrf='errado').status_code == 400


def test_consulta_foto_zip_e_caminho_invalido(cliente):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    nome = _enviar(cliente, csrf=csrf).get_json()['nome']
    data = _finalizar(cliente, csrf=csrf).get_json()['data']
    html = cliente.get(f'/consultar?data={data}').get_data(as_text=True)
    assert 'CARGA-123' in html
    assert cliente.get(f'/foto/{data}/CARGA-123/{nome}').data == JPG
    z = cliente.get(f'/baixar/{data}/CARGA-123.zip')
    assert z.status_code == 200 and z.data[:2] == b'PK'
    assert cliente.get(f'/foto/{data}/..%5C..%5Capp/app.py').status_code == 404
    assert cliente.get('/foto/../x/y.jpg').status_code == 404


# --- computadores (só consulta) ---
def _parear_computador(c, nome='PC Faturamento'):
    import aparelhos
    token = aparelhos.criar_convite(nome, aparelhos.COMPUTADOR)
    assert 'Liberar este computador' in c.get(f'/parear/{token}').get_data(as_text=True)
    assert c.post(f'/parear/{token}', data={'csrf': _csrf(c, f'/parear/{token}')}).status_code == 302
    return token


def test_computador_so_consulta(modulo, cliente):
    _parear_computador(cliente)
    r = cliente.get('/')
    assert r.status_code == 302 and r.headers['Location'].endswith('/consultar')
    html = cliente.get('/consultar').get_data(as_text=True)
    assert 'PC Faturamento' in html and 'Enviar fotos' not in html
    csrf = _csrf(cliente, '/consultar')
    assert _enviar(cliente, csrf=csrf).status_code == 401
    assert cliente.get('/api/rascunho').status_code == 401
    assert cliente.get('/api/hoje').status_code == 401
    assert cliente.delete('/api/rascunho/CARGA-123', headers={'X-CSRF': csrf}).status_code == 401
    assert cliente.delete('/api/rascunho/CARGA-123/x.jpg', headers={'X-CSRF': csrf}).status_code == 401
    assert _finalizar(cliente, csrf=csrf).status_code == 401
    assert cliente.get('/rascunho/mini/CARGA-123/x.jpg').status_code == 302
    assert cliente.get('/aparelhos').status_code == 302  # não é TI

    # vê as fotos que um celular finalizou
    cel = modulo.app.test_client()
    _parear(cel)
    csrf_cel = _csrf(cel, '/')
    nome = _enviar(cel, csrf=csrf_cel).get_json()['nome']
    data = _finalizar(cel, csrf=csrf_cel).get_json()['data']
    assert 'CARGA-123' in cliente.get(f'/consultar?data={data}').get_data(as_text=True)
    assert cliente.get(f'/foto/{data}/CARGA-123/{nome}').data == JPG
    assert cliente.get(f'/mini/{data}/CARGA-123/{nome}').status_code == 200
    assert cliente.get(f'/baixar/{data}/CARGA-123.zip').status_code == 200


def test_ti_libera_este_computador_e_continua_depois_de_sair(cliente):
    import aparelhos
    _entrar_ti(cliente)
    csrf = _csrf(cliente, '/aparelhos')
    assert cliente.post('/aparelhos/este-computador', data={'nome': 'PC TI'}).status_code == 400  # sem CSRF
    assert cliente.post('/aparelhos/este-computador', data={'nome': 'PC TI', 'csrf': csrf}).status_code == 302
    html = cliente.get('/aparelhos').get_data(as_text=True)
    assert 'foi liberado como' in html and 'Este navegador' in html
    [ap] = aparelhos.listar()
    assert ap['nome'] == 'PC TI' and ap['tipo'] == 'computador'
    # de novo no mesmo navegador: não cria outro
    cliente.post('/aparelhos/este-computador', data={'nome': 'PC TI 2', 'csrf': _csrf(cliente, '/aparelhos')})
    assert len(aparelhos.listar()) == 1
    assert cliente.post('/sair', data={'csrf': _csrf(cliente, '/aparelhos')}).status_code == 302
    assert cliente.get('/aparelhos').status_code == 302  # já não é TI
    assert cliente.get('/consultar').status_code == 200  # mas continua consultando
    assert cliente.get('/').headers['Location'].endswith('/consultar')
    assert _enviar(cliente, csrf=_csrf(cliente, '/consultar')).status_code == 401


def test_ti_gera_link_de_computador(modulo, cliente):
    import aparelhos
    _entrar_ti(cliente)
    csrf = _csrf(cliente, '/aparelhos')
    assert cliente.post('/aparelhos/convite', data={'nome': 'PC 2', 'tipo': 'tablet', 'csrf': csrf}).status_code == 400
    html = cliente.post('/aparelhos/convite', data={'nome': 'PC 2', 'tipo': 'computador', 'csrf': csrf}
                        ).get_data(as_text=True)
    assert '<svg viewBox' not in html and 'Copiar link' in html
    token = re.search(r'/parear/([\w-]+)', html).group(1)
    outro = modulo.app.test_client()
    assert outro.post(f'/parear/{token}', data={'csrf': _csrf(outro, f'/parear/{token}')}).status_code == 302
    assert [a['tipo'] for a in aparelhos.listar()] == ['computador']
    assert outro.get('/').headers['Location'].endswith('/consultar')


# --- gerenciamento ---
def _ids():
    import aparelhos
    return {a['nome']: a['id'] for a in aparelhos.listar()}


def _ti_cliente(modulo):
    ti = modulo.app.test_client()
    _entrar_ti(ti)
    return ti, _csrf(ti, '/aparelhos')


def test_renomear(modulo, cliente):
    import aparelhos
    _parear(cliente)
    _parear(modulo.app.test_client(), 'Doca 2')
    ti, csrf = _ti_cliente(modulo)
    ids = _ids()
    assert ti.post(f'/aparelhos/{ids["Doca 1"]}/renomear', data={'nome': 'X1'}).status_code == 400  # sem CSRF
    ti.post(f'/aparelhos/{ids["Doca 1"]}/renomear', data={'nome': 'doca 2', 'csrf': csrf})
    assert 'Já existe um aparelho ativo' in ti.get('/aparelhos').get_data(as_text=True)
    ti.post(f'/aparelhos/{ids["Doca 1"]}/renomear', data={'nome': 'x', 'csrf': csrf})
    assert set(_ids()) == {'Doca 1', 'Doca 2'}
    ti.post(f'/aparelhos/{ids["Doca 1"]}/renomear', data={'nome': '  Doca   Norte ', 'csrf': csrf})
    assert _ids()['Doca Norte'] == ids['Doca 1']
    ti.post(f'/aparelhos/{ids["Doca 1"]}/renomear', data={'nome': 'DOCA NORTE', 'csrf': csrf})  # o próprio nome
    assert 'DOCA NORTE' in _ids()
    assert '_DOCA-NORTE_' in _enviar(cliente).get_json()['nome']  # as próximas fotos saem com o nome novo
    with pytest.raises(aparelhos.NomeInvalido):
        aparelhos.criar_convite('Doca norte')


def test_reativar_confere_nome(modulo, cliente):
    import aparelhos
    _parear(cliente)
    ti, csrf = _ti_cliente(modulo)
    ap_id = _ids()['Doca 1']
    ti.post(f'/aparelhos/{ap_id}/revogar', data={'csrf': csrf})
    assert cliente.get('/consultar').status_code == 302
    assert not aparelhos.reativar('inventado')
    _parear(modulo.app.test_client(), 'doca 1')  # outro assumiu o nome enquanto estava bloqueado
    ti.post(f'/aparelhos/{ap_id}/reativar', data={'csrf': csrf})
    assert 'Renomeie um dos dois' in ti.get('/aparelhos').get_data(as_text=True)
    assert cliente.get('/consultar').status_code == 302
    # renomeia o bloqueado e reativa: volta a funcionar sem liberar de novo
    ti.post(f'/aparelhos/{ap_id}/renomear', data={'nome': 'Doca 1 antigo', 'csrf': csrf})
    assert ti.post(f'/aparelhos/{ap_id}/reativar', data={'csrf': csrf}).status_code == 302
    assert cliente.get('/').status_code == 200
    assert not aparelhos.reativar(ap_id)  # já está ativo


def test_excluir_so_bloqueado(modulo, cliente):
    _parear(cliente)
    ti, csrf = _ti_cliente(modulo)
    ap_id = _ids()['Doca 1']
    assert ti.post(f'/aparelhos/{ap_id}/excluir', data={'csrf': 'errado'}).status_code == 400
    ti.post(f'/aparelhos/{ap_id}/excluir', data={'csrf': csrf})
    assert 'Só dá para excluir' in ti.get('/aparelhos').get_data(as_text=True)
    assert cliente.get('/').status_code == 200
    ti.post(f'/aparelhos/{ap_id}/revogar', data={'csrf': csrf})
    ti.post(f'/aparelhos/{ap_id}/excluir', data={'csrf': csrf})
    assert _ids() == {}
    assert cliente.get('/').status_code == 302


def test_aparelho_nao_gerencia(cliente):
    _parear(cliente)
    csrf = _csrf(cliente, '/')
    ap_id = _ids()['Doca 1']
    for acao in ('renomear', 'revogar', 'reativar', 'excluir'):
        assert cliente.post(f'/aparelhos/{ap_id}/{acao}', data={'csrf': csrf, 'nome': 'Novo'}).status_code == 302
    assert cliente.post('/aparelhos/este-computador', data={'csrf': csrf, 'nome': 'PC'}).status_code == 302
    assert _ids() == {'Doca 1': ap_id}


def test_convite_cujo_nome_foi_assumido_depois(modulo, cliente):
    import aparelhos
    token = aparelhos.criar_convite('Doca 5')
    _parear(cliente, 'Doca 6')
    aparelhos.renomear(_ids()['Doca 6'], 'Doca 5')
    outro = modulo.app.test_client()
    r = outro.post(f'/parear/{token}', data={'csrf': _csrf(outro, f'/parear/{token}')})
    assert r.status_code == 409 and 'Já existe um aparelho ativo' in r.get_data(as_text=True)
    assert outro.get('/').status_code == 302
    assert aparelhos.convite(token) is None  # consumido
    with pytest.raises(aparelhos.NomeInvalido):
        aparelhos.liberar_direto('DOCA 5')


def test_tela_aparelhos_grupos_e_sem_uso(modulo, cliente):
    import aparelhos
    _parear(cliente)
    _parear_computador(modulo.app.test_client())
    _parear(modulo.app.test_client(), 'Doca Velha')
    ids = _ids()
    agora = aparelhos.time.time()
    with aparelhos.closing(aparelhos._con()) as con, con:
        con.execute('UPDATE aparelhos SET ultimo_uso = ?, criado_em = ? WHERE id = ?',
                    (agora - 45 * 86400, agora - 90 * 86400, ids['Doca Velha']))
    aparelhos.revogar(ids['PC Faturamento'])
    ti, _ = _ti_cliente(modulo)
    html = ti.get('/aparelhos').get_data(as_text=True)
    cel = html[html.index('id="celulares"'):html.index('id="computadores"')]
    comp = html[html.index('id="computadores"'):html.index('id="bloqueados"')]
    bloq = html[html.index('id="bloqueados"'):]
    assert 'Doca 1' in cel and 'Doca Velha' in cel and '<span class="contagem">2</span>' in cel
    assert '<span class="contagem">0</span>' in comp
    assert 'PC Faturamento' in bloq and 'Reativar' in bloq and 'Excluir' in bloq
    assert html.count('Sem uso há mais de 30 dias') == 1 and 'há 45 dias' in html


def test_ha(modulo):
    agora = modulo.time.time()
    assert modulo._ha(None) == '—'
    assert modulo._ha(agora - 30) == 'agora há pouco'
    assert modulo._ha(agora - 600) == 'há 10 min'
    assert modulo._ha(agora - 3 * 3600) == 'há 3 h'
    assert modulo._ha(agora - 86400 - 60) == 'ontem'
    assert modulo._ha(agora - 3 * 86400) == 'há 3 dias'
    assert modulo._ha(agora - 90 * 86400) == 'há 3 meses'


# --- migração do banco ---
BANCO_V0 = '''
CREATE TABLE aparelhos (
    id TEXT PRIMARY KEY, nome TEXT NOT NULL, ativo INTEGER NOT NULL DEFAULT 1,
    criado_em INTEGER NOT NULL, ip_pareamento TEXT, ultimo_uso INTEGER, revogado_em INTEGER);
CREATE TABLE convites (
    hash TEXT PRIMARY KEY, nome TEXT NOT NULL, criado_em INTEGER NOT NULL,
    expira_em INTEGER NOT NULL, usado INTEGER NOT NULL DEFAULT 0);
INSERT INTO aparelhos (id, nome, criado_em, ultimo_uso) VALUES ('abc123', 'Doca Antiga', 1, 1);
INSERT INTO aparelhos (id, nome, ativo, criado_em, revogado_em) VALUES ('def456', 'Doca Perdida', 0, 1, 2);
'''


def test_migra_banco_antigo_sem_perder_aparelhos(modulo, tmp_path):
    import sqlite3
    import aparelhos
    pasta = tmp_path / 'dados'
    pasta.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(pasta / 'aparelhos.db')
    con.executescript(BANCO_V0)
    con.close()

    c = modulo.app.test_client()
    with c.session_transaction() as s:  # celular liberado antes da migração, com o cookie de sempre
        s['ap'] = 'abc123'
    assert c.get('/').status_code == 200
    lista = {a['id']: a for a in aparelhos.listar()}
    assert (lista['abc123']['tipo'], lista['abc123']['ativo']) == ('celular', 1)
    assert (lista['def456']['tipo'], lista['def456']['ativo']) == ('celular', 0)
    con = sqlite3.connect(pasta / 'aparelhos.db')
    try:
        assert con.execute('PRAGMA user_version').fetchone()[0] == aparelhos.VERSAO_ESQUEMA
        assert 'tipo' in {r[1] for r in con.execute('PRAGMA table_info(convites)')}
    finally:
        con.close()
    token = aparelhos.criar_convite('PC Novo', aparelhos.COMPUTADOR)
    assert aparelhos.convite(token) == {'nome': 'PC Novo', 'tipo': 'computador'}
    assert len(aparelhos.listar()) == 2  # abrir de novo (já migrado) não muda nada


def test_cli_listar_e_parear_computador(modulo, capsys):
    import aparelhos
    aparelhos.main(['parear', '--computador', 'PC CLI'])
    assert '/parear/' in capsys.readouterr().out
    aparelhos.liberar_direto('PC Mesa', aparelhos.COMPUTADOR)
    aparelhos.main(['listar'])
    out = capsys.readouterr().out
    assert 'computador' in out and 'PC Mesa' in out
    with pytest.raises(SystemExit):
        aparelhos.main(['parear', '--tablet', 'X1'])
