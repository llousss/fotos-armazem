"""Sobe o sistema na porta de teste (18000) com pastas descartáveis em dados/teste.

Não usa o .env nem as fotos de verdade. Senha do TI no teste: a de ADMIN_SENHA abaixo.
  python tests/servidor_teste.py
"""
import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
os.environ.update(PORT='18000', HOST='127.0.0.1', ADMIN_SENHA='teste-local-18000',
                  FOTOS_DIR=str(RAIZ / 'dados' / 'teste' / 'fotos'), DADOS_DIR=str(RAIZ / 'dados' / 'teste'),
                  DISCO_MIN_LIVRE_MB='0')
sys.path.insert(0, str(RAIZ))
import app  # noqa: E402

app.main()
