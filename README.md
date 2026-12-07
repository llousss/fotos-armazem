# Fotos do armazém

[![testes](https://github.com/llousss/fotos-armazem/actions/workflows/testes.yml/badge.svg)](https://github.com/llousss/fotos-armazem/actions/workflows/testes.yml)

Página web aberta no navegador do celular que envia as fotos de conferência da carga para uma pasta do servidor, sem cabo e sem aplicativo instalado.

> Cópia anonimizada de um sistema em produção numa transportadora: nomes, dados e endereços foram trocados; a lógica é a original.

## O problema

As fotos de conferência das cargas ficavam presas no celular do conferente. Eram passadas por cabo quando alguém lembrava, sem padrão de nome nem de pasta, e o escritório não as achava depois. Instalar aplicativo nos aparelhos do armazém ou pedir senha no chão de armazém não era opção.

## Como funciona

```mermaid
flowchart LR
    A[TI gera QR de uso único] --> B[Celular liberado]
    B --> C[Conferente: nº da carga + fotos]
    C -->|reduz no aparelho, 4 envios em paralelo| D[Rascunho no servidor]
    D -->|Finalizar| E[FOTOS_DIR/data/carga]
    E --> F[Consulta e .zip no escritório]
```

- O TI libera cada celular uma vez: gera na tela Aparelhos um convite que vale 10 minutos e um uso; o celular lê o QR, confirma e passa a ter um cookie de sessão assinado. Não há senha no armazém.
- O conferente digita a carga e tira ou escolhe as fotos (lotes de 40–50 de uma vez). Cada foto é reduzida no próprio aparelho por Web Workers (`static/preparo.js`) e sobe assim que é escolhida, até 4 ao mesmo tempo, para um rascunho daquele aparelho no servidor. Falha de rede tenta de novo; recarregar a página retoma o rascunho.
- **Finalizar carga** só move os arquivos do rascunho para `FOTOS_DIR\AAAA-MM-DD\<CARGA>\<CARGA>_HHMMSS_<APARELHO>_NN.jpg`. Rascunho esquecido por 7 dias é apagado ao iniciar e, depois, no máximo uma vez por dia durante o uso.
- No escritório, a pasta é aberta pelo Explorer (compartilhamento somente leitura) ou pela tela Consultar, que lista por dia, busca por carga e baixa um `.zip`. Um computador também pode ser liberado só para consulta.

## Telas

Capturas do sistema rodando localmente com pastas descartáveis; fotos (imagens geradas por script), cargas e aparelhos são fictícios.

![Tela de envio](docs/telas/envio.png)
*Celular liberado: digita a carga, tira ou escolhe as fotos e vê as cargas finalizadas no dia.*

![Consulta de fotos](docs/telas/consulta.png)
*Consulta por dia e carga, com miniaturas e download da carga em .zip.*

![Aparelhos](docs/telas/aparelhos.png)
*Área do TI: convite de uso único (QR para celular, link para computador) e lista de aparelhos liberados e bloqueados.*

## Decisões técnicas

- **Sem senha, mas com controle** — o aparelho só ganha sessão por um convite de 144 bits, de uso único e com 10 minutos de validade; no SQLite fica só o hash. A revogação é conferida a cada requisição, então bloquear um celular perdido corta o acesso na hora.
- **Rascunho no servidor, Finalizar como `rename`** — o envio acontece enquanto a pessoa ainda escolhe as fotos; finalizar é mover arquivos no mesmo disco, instantâneo. A consulta e a pasta compartilhada só enxergam cargas finalizadas, e uma página recarregada não perde nada.
- **A pasta é o registro** — não há banco de fotos: data, carga e nome do arquivo saem do caminho, validados por regex antes de tocar no disco. O tipo do arquivo é conferido pelos primeiros bytes (JPG, PNG, WEBP, HEIC), o nome é gerado pelo servidor e a gravação nunca sobrescreve.

Outros controles: CSRF em todo POST/DELETE, CSP `default-src 'self'`, `X-Frame-Options: DENY`, 5 senhas erradas do TI por IP bloqueiam 15 minutos, checagem de disco livre antes de aceitar foto. Limitação conhecida: é HTTP sem TLS, pensado só para a rede interna.

## Stack

Python 3, Flask + Waitress, SQLite (aparelhos e convites, com migração por `PRAGMA user_version`), Pillow (miniaturas), segno (QR code), JavaScript sem framework com Web Workers e `OffscreenCanvas`, pytest.

## Como rodar

Precisa de Python 3.10+. Não depende de ERP nem de banco externo: roda inteiro na máquina.

```bash
python -m venv .venv
.venv\Scripts\activate             # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env             # defina ADMIN_SENHA (10+ caracteres) e FOTOS_DIR
python app.py                      # http://IP-DA-MAQUINA:8000 (variável PORT)
```

Teste local sem `.env` e com pastas descartáveis em `dados/teste` (porta 18000, senha do TI definida no próprio script):

```bash
python tests/servidor_teste.py
```

Para liberar um celular sem a área do TI: `python aparelhos.py parear "Celular Doca 1"` (`--computador` para um PC de consulta; `python aparelhos.py listar` mostra os aparelhos).

## Testes

```bash
pip install pytest
python -m pytest
```

35 testes cobrem: entrada sem pareamento, convite de uso único e expirado, bloqueio e reativação de aparelho, nome único, computador só com consulta, CSRF, bloqueio por senha errada, envio com tipo conferido pelo conteúdo, rascunho, finalizar e descartar, limpeza de rascunhos velhos, caminhos inválidos, consulta por dia e `.zip`, migração do banco antigo e a linha de comando.

O GitHub Actions (`.github/workflows/testes.yml`) roda a suíte em `windows-latest` a cada push na `main` e em todo pull request.

## Estrutura

```text
app.py               rotas Flask, sessão, CSRF, cabeçalhos
aparelhos.py         aparelhos liberados e convites (SQLite) + linha de comando
fotos.py             validação, rascunho, finalização e consulta das fotos
configuracao.py      ordem de leitura do .env e do arquivo comum
static/app.js        fila de envio no celular (progresso, tentar de novo)
static/preparo.js    Web Worker que reduz e comprime as fotos
templates/           telas (envio, consulta, aparelhos, área do TI)
tests/               pytest + servidor de teste local
docs/telas/          capturas de tela com dados fictícios
```

---

Código publicado para avaliação técnica. Sem licença de uso. Portfólio: https://matheusggl.pages.dev
