# Base de Sessões NAT — Tasks

## Execution Protocol (MANDATORY -- do not skip)

Implement these tasks with the `tlc-spec-driven` skill: **activate it by name and follow its Execute flow and Critical Rules.** Do not search for skill files by filesystem path. The skill is the source of truth for the full flow (per-task cycle, sub-agent delegation, adequacy review, Verifier, discrimination sensor).

**If the skill cannot be activated, STOP and tell the user — do not proceed without it.**

---

**Spec**: `.specs/features/base-sessoes/spec.md`
**Design**: `.specs/features/base-sessoes/design.md`
**Status**: Draft (aguardando aprovação)

---

## Test Coverage Matrix

> Gerada do código, das diretrizes do projeto e da spec — confirmar antes do Execute. Diretrizes encontradas: `pytest.ini` (marcadores, `--strict-markers`), `README.md` (seção Testes: `poetry run pytest`), `.specs/STATE.md` AD-002 (venv do Poetry). Sem limite de cobertura configurado → padrões fortes aplicados.

| Camada | Teste exigido | Expectativa de cobertura | Onde | Comando |
| ------ | ------------- | ------------------------ | ---- | ------- |
| Lógica pura (`pareamento`, `janela`, `concorrencia`, campos da sessão) | unit | Todos os ramos; 1:1 com os ACs da spec; cada caso de borda listado tem teste | `tests/unit/test_*.py` | `poetry run python -m pytest tests/unit -q` |
| Config | unit | Cada validação nova (retenção < 12, fonte inválida) | `tests/unit/test_config_sessoes.py` | idem |
| Fonte de arquivos (SSH/local) | unit | Filtro de nomes, ordem, `current` ignorado, classificação dos erros; SSH com paramiko simulado | `tests/unit/test_coletor_fonte.py` | idem |
| Repositório das sessões (PostgreSQL) | integration (`@pytest.mark.postgres`) | Cada consulta e gravação do design + caminhos de erro; colunas geradas e índices exercitados | `tests/integracao/test_sessao_repo_*.py` | `poetry run python -m pytest -m postgres -q` |
| Ciclo do coletor (fonte local + PostgreSQL) | integration (`postgres`) | Todos os ACs do coletor (BASE-01..09) de ponta a ponta + casos de borda | `tests/integracao/test_coletor_ciclo.py` | idem |
| Serviço da busca (`BaseSessoesService`) | unit (repositório simulado) | 1:1 com os ACs da busca; 404, aviso, 503, 504 | `tests/test_base_service.py` | `poetry run python -m pytest tests/test_base_service.py -q` |
| Rotas (`/flows*`, `/coletor/status`) | integration (TestClient) | Feliz + bordas + erros de cada rota tocada; 401/403 | `tests/test_rotas_base.py` | `poetry run python -m pytest tests/test_rotas_base.py -q` |
| Migrações | integration (`postgres`) | `upgrade head` cria tudo; `downgrade base` limpa | `tests/integracao/test_migracoes.py` | `-m postgres` |
| Frontend (`script.js`) | manual | Verificação no navegador com payload sintético (o projeto não tem harness JS) | — | — |
| Units do systemd / README | none | Só revisão | `deploy/`, `README.md` | — |

## Parallelism Assessment

> Gerada do código — confirmar antes do Execute.

| Tipo | Paralelo? | Isolamento | Evidência |
| ---- | --------- | ---------- | --------- |
| unit | Sim | Funções puras ou dependências simuladas (`MagicMock(spec=FlowRepository)`) | `tests/conftest.py`, `tests/test_flow_interval.py` |
| integration `postgres` | **Não** | Um banco de teste compartilhado, limpo com `TRUNCATE` entre testes | Fixture nova `banco_sessoes` (T2) |
| integration rotas | Sim | `app.dependency_overrides` por teste, repositório simulado | `tests/conftest.py::client` |

## Gate Check Commands

> Gerada do código — confirmar antes do Execute. Pré-requisito: venv do Poetry com dependências (`poetry install` + `poetry run pip install -r requirements-dev.txt`) e, para `postgres`, `PLOG_TEST_SESSOES_DATABASE_URL` apontando para um `postgres:16` local (Docker). `tests/test_api.py` tem 7 falhas 401 pré-existentes (dívida conhecida): fica fora do gate.

| Nível | Quando | Comando |
| ----- | ------ | ------- |
| Quick | Tarefas só com unit | `poetry run python -m pytest tests/unit -q` |
| Full | Tarefas com integração | `poetry run python -m pytest -q --ignore=tests/test_api.py` (com `PLOG_TEST_SESSOES_DATABASE_URL` definido; sem ele os `postgres` são pulados e **o gate não conta**) |
| Build | Fim de fase | Full + `poetry run python -m pytest -m postgres -q` explícito + `poetry run python -c "import main"` |

**Linha de base:** 156 funções de teste hoje (7 falhando em `test_api.py`). Nenhuma pode sumir.

---

## Execution Plan

7 fases → no Execute será oferecido um worker por fase (sequencial), depois o Verifier.

### Fase 0: Pré-requisito no servidor

```
T0
```

### Fase 1: Fundação

```
T1 → T2
```

### Fase 2: Núcleo puro (ordem livre)

```
T1 ─┬→ T3 [P] → T4
    ├→ T5 [P]
    └→ T6 [P]
```

### Fase 3: Coletor

```
T0, T1 → T7
T2, T4 → T8
T7, T8 → T9
```

### Fase 4: Busca

```
T2, T5 → T10
T6, T10 → T11
T10, T11 → T12
T12 → T13
```

### Fase 5: Operação

```
T8 → T14
T9 → T15
T9, T14, T15 → T16
```

### Fase 6: Tela

```
T13 → T17
```

---

## Task Breakdown

### T0: Confirmar arquivos nfcapd e formato do horário no servidor de flows ✅ (2026-12-09)

**What**: Registrar, com saída real, o nome e a rotação dos arquivos `nfcapd`, o nome do arquivo em gravação e o formato de `t_event`.
**Where**: `.specs/features/base-sessoes/arquivos-nfcapd.md`
**Depends on**: None
**Reuses**: método de `sessoes-nat/nfdump-filtro.md`
**Requirement**: BASE-01, BASE-12

**Tools**: o usuário roda pela VPN (o Claude não tem acesso ao servidor de flows): `ls -la /var/flows/rj02bd01/<hoje>/<hora>/`, `nfdump -V`, `nfdump -r <um arquivo> -o json | head -60`.

**Done when**:

- [x] Padrão do nome confirmado (ou corrigido) e quantos arquivos por hora
- [x] Nome do arquivo em gravação confirmado
- [x] Carimbo do nome = início ou fim do intervalo, confirmado comparando com os `t_event` do arquivo
- [x] Formato de `t_event` (com ou sem fuso) registrado
- [x] Design atualizado se algo divergir

**Tests**: none (levantamento) | **Gate**: —
**Commit**: `docs(specs): record nfcapd file layout and timestamp format`

---

### T1: Dependências e configuração da base ✅ (2026-12-09)

**What**: Adicionar SQLAlchemy e psycopg 3 e as variáveis novas, com validação.
**Where**: `pyproject.toml`, `poetry.lock`, `requirements.txt`, `app/core/config.py`, `tests/unit/test_config_sessoes.py`
**Depends on**: None
**Reuses**: padrão `os.getenv` de `config.py`
**Requirement**: BASE-15 (AC4), BASE-14

**Done when**:

- [x] `sqlalchemy (>=2.0,<3)` e `psycopg[binary] (>=3.2,<4)` declarados; lock atualizado
- [x] `SESSOES_DATABASE_URL`, `BUSCA_FONTE` (`base`|`nfdump`, padrão `base`), `RETENCAO_MESES` (padrão 12), `BUSCA_TIMEOUT_S` (60), `COLETOR_MAX_ARQUIVOS` (2000), `NFCAPD_INTERVALO_MIN` (5), `COLETOR_ATRASO_MAX_MIN` (30), `COLETOR_FOLGA_S` (60)
- [x] `RETENCAO_MESES < 12` ou `BUSCA_FONTE` inválida levantam erro ao carregar a config, com mensagem
- [x] Gate quick passa (60 em `tests/unit`); suíte: 154 passam (149 + 5 novos), 7 falhas antigas de `test_api.py`

**Tests**: unit | **Gate**: quick
**Commit**: `feat(config): add session database settings`

---

### T2: Engine, migrações e fixture do PostgreSQL ✅ (2026-12-09)

**What**: Engine das sessões, ambiente alembic próprio e migração inicial (extensão, 3 tabelas, colunas geradas, 5 índices), mais a fixture de teste.
**Where**: `app/database/sessoes.py`, `alembic_sessoes.ini`, `alembic_sessoes/env.py`, `alembic_sessoes/versions/0001_base_sessoes.py`, `pytest.ini` (marcador `postgres`), `tests/integracao/conftest.py`, `tests/integracao/test_migracoes.py`
**Depends on**: T1
**Reuses**: `alembic/env.py` como molde
**Requirement**: BASE-10 (modelo), BASE-06 (tabela `arquivos`)

**Done when**:

- [x] `alembic -c alembic_sessoes.ini upgrade head` cria `arquivos`, `coletor_ciclos`, `sessoes`, índices e `btree_gist`; `downgrade base` remove
- [x] `periodo` e `bloco` calculados como no design; sessão de 0 s (`abertura = fechamento`) se sobrepõe a uma janela que contém o instante
- [x] Linha com `abertura > fechamento` é recusada (o PostgreSQL calcula `periodo` antes do `CHECK` e recusa com `DataError`; o `CHECK` fica como segunda barreira)
- [x] Fixture `banco_sessoes` aplica a migração uma vez e faz `TRUNCATE` entre testes; pula sem `PLOG_TEST_SESSOES_DATABASE_URL`
- [x] Gate full passa com o banco de teste: 162 passam (153 + 9), 7 falhas antigas de `test_api.py`; sem a URL os 9 são pulados

**Tests**: integration | **Gate**: full
**Commit**: `feat(db): add postgres schema for nat sessions`

---

### T3: Funções puras dos campos da sessão [P] ✅ (2026-12-09)

**What**: Extrair a regra do protocolo preferido e os limites do bloco para funções puras, usadas pelo `FlowService` sem mudar comportamento.
**Where**: `app/parsers/campos_sessao.py`, `app/services/flow_service.py` (usa), `tests/unit/test_campos_sessao.py`
**Depends on**: T1
**Reuses**: `_protocolo_da_sessao` (`flow_service.py:52`), `_port_block_limits`, `_protocol_name`
**Requirement**: BASE-02, BASE-03 (protocolo da sessão)

**Done when**:

- [x] `protocolo_preferido(*eventos) -> str` e `limites_bloco(evento) -> (inicio, fim)` (fim = início quando ausente ou menor)
- [x] `FlowService` delega para elas; testes existentes de protocolo seguem verdes
- [x] Gate quick passa (72 em `tests/unit`); `preferir_protocolo(*nomes)` acrescentada para o coletor comparar o protocolo gravado com o do evento; teste da delegação fecha o gap "protocolo do par" da sessoes-nat

**Tests**: unit | **Gate**: quick
**Commit**: `refactor(parsers): extract session field helpers`

---

### T4: Pareamento puro do coletor ✅ (2026-12-09)

**What**: `planejar(eventos, abertas) -> Plano` com a pilha LIFO semeada pelas abertas do banco.
**Where**: `app/coletor/__init__.py`, `app/coletor/pareamento.py`, `tests/unit/test_pareamento.py`
**Depends on**: T3
**Reuses**: `classificar_evento`, `chave_sessao`, `timestamp_evento`, funções do T3
**Requirement**: BASE-02, BASE-03, BASE-04, BASE-05

**Done when** (um teste por item):

- [x] create → nova aberta
- [x] create + delete no mesmo arquivo → nova fechada com duração certa
- [x] delete de chave com aberta no banco → `Fechamento(id, …)`
- [x] delete fecha a de **abertura mais recente** entre banco e arquivo (LIFO)
- [x] realocação A/A/B/B → duas sessões, sem cruzar
- [x] delete sem candidata, ou anterior a todas as aberturas → nova parcial
- [x] create com parcial vizinha da mesma chave (fechamento até `folga` depois) → `Completar` em vez de nova aberta; fora da folga → nova aberta (caso real da T0: delete às 10:59:59.8 no arquivo `…1055`, create às 10:59:59.5 no `…1100`)
- [x] evento não pareável → nova indefinida com o que for legível
- [x] eventos fora de ordem no arquivo → pareados pela ordem real
- [x] protocolo 0 no create e válido no delete → sessão com o válido
- [x] contagem (creates, deletes, parciais, indefinidos) confere
- [x] Gate quick passa (31 testes no pareamento); sensor: 9/9 defeitos injetados pegos (LIFO, `abertura ≤`, teto da folga, aberta no intervalo, parcial mais próxima, ordem real, protocolo, parcial reaproveitada, validação de IP)

**Tests**: unit | **Gate**: quick
**Commit**: `feat(coletor): add pure lifo pairing planner`

---

### T5: Trechos da janela [P] ✅ (2026-12-09)

**What**: `trechos(query) -> List[(início, fim)]` conforme o design.
**Where**: `app/services/janela.py`, `tests/unit/test_janela.py`
**Depends on**: T1
**Reuses**: `FlowQuery.dias()`, `FlowQuery.horas()`
**Requirement**: BASE-10

**Done when**:

- [x] 1 dia sem horas → `[d 00:00, d+1 00:00)`
- [x] N dias sem horas → um trecho só
- [x] horas 14–16 em 2 dias → dois trechos `[14:00, 17:00)`
- [x] 22→2 → `[d 00:00, d 03:00)` e `[d 22:00, d+1 00:00)` por dia, unidos entre dias seguidos
- [x] Gate quick passa

**Tests**: unit | **Gate**: quick
**Commit**: `feat(busca): add query window builder`

---

### T6: Funções puras de concorrência [P] ✅ (2026-12-09)

**What**: Extrair pico, curva e reamostragem do `FlowService` para funções puras.
**Where**: `app/services/concorrencia.py`, `app/services/flow_service.py` (delega), `tests/unit/test_concorrencia.py`
**Depends on**: T1
**Reuses**: `_pico_concorrencia`, `_serie_concorrencia`, `_reamostrar_serie`
**Requirement**: BASE-13

**Done when**:

- [x] `pico(intervalos)`, `curva(intervalos_com_proto, ...)`, `reamostrar(pontos, alvo)` com o mesmo resultado de hoje
- [x] Fechar antes de abrir no empate; abertos sem fechamento estendidos (`fim=None` no lugar do sentinela `datetime.max`); `pico` conferido contra força bruta em 200 sorteios
- [x] `tests/test_anomalias.py` segue verde sem alteração
- [x] Gate quick passa

**Tests**: unit | **Gate**: quick
**Commit**: `refactor(services): extract concurrency helpers`

---

### T7: Fonte de arquivos do coletor ✅ (2026-12-09)

**What**: `ArquivoNfcapd`, `FonteLocal`, `FonteSSH` e os dois erros.
**Where**: `app/coletor/fonte.py`, `tests/unit/test_coletor_fonte.py`
**Depends on**: T0, T1
**Reuses**: `FlowRepository._connect/_exec_nfdump/_parse_nfdump_json/_run_local_nfdump`
**Requirement**: BASE-01

**Done when**:

- [x] Só nomes `^<prefixo>\.\d{12}(\.json)?$`; `*.current.*` e lixo ignorados
- [x] Ordem cronológica pelo carimbo, atravessando pastas de dia e hora; `listar(desde)` filtra
- [x] Pasta de dia inexistente ou vazia é pulada sem erro
- [x] `ler` usa `nfdump -r <arquivo> -o json` com `shlex.quote`; "No matching flows" → lista vazia
- [x] Queda de conexão → `FonteIndisponivelError`; nfdump ≠ 0 ou JSON inválido → `ArquivoIlegivelError`
- [x] Gate quick passa (30 testes da fonte; 151 em `tests/unit`). Achado: `re.match` com `$` aceitava nome terminado em `
`; trocado por `fullmatch`

**Tests**: unit | **Gate**: quick
**Commit**: `feat(coletor): add nfcapd file sources`

---

### T8: Repositório — gravação do coletor ✅ (2026-12-09)

**What**: Métodos do coletor no `SessaoRepository`.
**Where**: `app/repositories/sessao_repository.py`, `tests/integracao/test_sessao_repo_coletor.py`
**Depends on**: T2, T4
**Reuses**: engine do T2, tipos do `Plano` (T4)
**Requirement**: BASE-06, BASE-07, BASE-08

**Cuidados vindos da T4** (o pareamento devolve estes casos; a gravação e a busca precisam tratá-los):

- `bloco_tamanho` pode ser `NULL` na chave: `abertas_por_chaves` e `parciais_recentes` comparam com `IS NOT DISTINCT FROM`, não com `=`.
- Indefinida sem bloco tem `bloco_inicio` `NULL`, e `int4range(NULL, NULL)` é infinito: o filtro de porta da busca precisa de `bloco_inicio IS NOT NULL` junto do `bloco @> porta`.
- Indefinida grava só a `abertura` (fechamento vazio, como no design), então `periodo` vai até o infinito: a busca precisa tratá-la como instante (`status = 'indefinida' AND abertura` dentro do trecho), senão ela aparece em toda janela posterior.

**Done when**:

- [x] `trava_coletor` devolve `False` numa segunda conexão enquanto a primeira segura
- [x] `abertas_por_chaves` traz só abertas das chaves pedidas, com `FOR UPDATE`
- [x] `aplicar` grava novas e fechamentos em lote e registra o arquivo `processado` na mesma transação; rollback desfaz os dois
- [x] `pendentes` exclui `processado` e `falhou`
- [x] `registrar_tentativa` incrementa e vira `falhou` na 3ª
- [x] `parciais_recentes` traz só parciais das chaves pedidas dentro da janela; `aplicar` executa os `Completar`
- [x] Registro de ciclos (`coletor_ciclos`) abre e fecha
- [x] Gate full passa (19 testes do repositório; 28 em `tests/integracao`); sensor: 6/6 defeitos pegos (`FOR UPDATE`, `IS NOT DISTINCT FROM`, guarda `status = 'aberta'` e guarda da parcial, limite de 3 tentativas). A guarda do fechamento sobreviveu na 1ª passada e ganhou teste próprio

**Tests**: integration | **Gate**: full
**Commit**: `feat(db): add collector write repository`

---

### T9: Ciclo e CLI `coletar` ✅ (2026-12-09)

**What**: Orquestração do ciclo (`python -m app.coletor coletar`).
**Where**: `app/coletor/ciclo.py`, `app/coletor/__main__.py`, `tests/integracao/test_coletor_ciclo.py`
**Depends on**: T7, T8
**Reuses**: `planejar` (T4), fontes (T7), repositório (T8)
**Requirement**: BASE-01 a BASE-09

**Done when** (fonte local + PostgreSQL, um teste por item):

- [x] Carga inicial: três dias de arquivos de exemplo processados em ordem; sessão aberta no dia 1 e fechada no dia 3 vira uma fechada
- [x] Rodar duas vezes não muda nenhuma linha
- [x] Arquivo ilegível no meio: os anteriores ficam, ele e os seguintes não; tentativa registrada
- [x] Na 3ª falha vira `falhou` e o ciclo seguinte processa os seguintes
- [x] Fonte fora do ar: nada gravado, nenhuma tentativa contada
- [x] Segundo coletor com a trava ocupada sai 0 sem processar
- [x] `--max-arquivos` limita a execução
- [x] Log por arquivo com eventos, creates, deletes, parciais, indefinidos e duração
- [x] Gate full passa (17 testes do ciclo, incluindo o caso real da T0 entre dois arquivos e a linha de comando); sensor: 5/5 defeitos pegos. Achado de desenho: o ciclo busca as abertas também das chaves com parcial vizinha, não só dos deletes (senão uma aberta antiga da chave não impediria completar a parcial errada)

**Tests**: integration | **Gate**: full
**Commit**: `feat(coletor): add collection cycle and cli`

---

### T10: Repositório — busca e resumo ✅ (2026-12-09)

**What**: `cobertura`, `buscar` e `resumo` no `SessaoRepository`.
**Where**: `app/repositories/sessao_repository.py`, `tests/integracao/test_sessao_repo_busca.py`
**Depends on**: T2, T5
**Reuses**: trechos (T5), `statement_timeout` de `BUSCA_TIMEOUT_S`
**Requirement**: BASE-10, BASE-11, BASE-13

**Atenção**: ver os "Cuidados vindos da T4" na T8 — porta com `bloco_inicio` nulo e indefinida tratada como instante.

**Done when**:

- [x] Aberta em 10/10 e fechada em 20/11 aparece na janela de 15/11 (caso do ofício)
- [x] Fechada antes da janela e aberta depois dela não aparecem; aberta sem fechamento aparece em qualquer janela posterior à abertura
- [x] Parcial aparece quando o fechamento cai em ou depois do início
- [x] IP casa origem, IP NAT ou roteador; porta casa dentro do bloco e não fora
- [x] Protocolo e estado compõem por E
- [x] Ordem por `coalesce(abertura, fechamento), id`; `total` e página corretos
- [x] `resumo` igual ao `_resumir` atual para o mesmo conjunto
- [x] `cobertura` = menor carimbo e último carimbo + intervalo
- [x] Timeout vira `ConsultaGrandeError`; banco fora vira `BaseIndisponivelError`
- [x] Gate full passa (19 testes; sensor: 10/10 defeitos pegos). A indefinida virou um instante no banco (AD-008: fechamento = abertura), o que resolveu o cuidado da T4 sem condição fora do índice; a porta exige `bloco_inicio IS NOT NULL`

**Tests**: integration | **Gate**: full
**Commit**: `feat(db): add session search queries`

---

### T11: Repositório — anomalias e série ✅ (2026-12-09)

**What**: Anomalias em SQL (pico recortado à janela) e `intervalos_da_origem`.
**Where**: `app/repositories/sessao_repository.py`, `tests/integracao/test_sessao_repo_anomalias.py`
**Depends on**: T6, T10
**Reuses**: `pico` (T6) como oráculo nos testes
**Requirement**: BASE-13

**Done when**:

- [x] Pico por origem × protocolo e total igual ao `pico()` sobre os mesmos intervalos recortados
- [x] Empate fecha antes de abre
- [x] Sessão aberta meses antes conta só dentro da janela
- [x] `abertas` por protocolo; indefinidas e parciais fora do pico
- [x] `intervalos_da_origem` só da origem pedida
- [x] Gate full passa (14 testes, incluindo 150 sorteios contra o `pico()` e a série batendo com o ranking; sensor: 7/7 defeitos pegos, o 7º depois de um teste novo de identidade). `intervalos_da_origem` devolve os mesmos recortes; o do último trecho que segue ativo fica sem fechamento

**Tests**: integration | **Gate**: full
**Commit**: `feat(db): add anomaly and series queries`

---

### T12: Serviço da busca na base ✅ (2026-12-09)

**What**: `BaseSessoesService` (`buscar_flows`, `detectar_anomalias`, `serie_ip`) e os campos novos da resposta.
**Where**: `app/services/base_service.py`, `app/schemas/flow.py` (`base_atualizada_ate`, `aviso`), `tests/test_base_service.py`
**Depends on**: T10, T11
**Reuses**: `FlowResponse`/`FlowSession`, `formatar_duracao`, `curva`/`reamostrar` (T6)
**Requirement**: BASE-10, BASE-12, BASE-13

**Done when** (repositório simulado):

- [x] Linha do banco vira `FlowSession` com abertura, fechamento, duração, bloco e estado
- [x] Janela toda fora da cobertura → `FlowNotFoundError`
- [x] Janela passando de `base_atualizada_ate` → `aviso` preenchido; dentro → `aviso` vazio
- [x] Abertas com `verificado_ate = base_atualizada_ate`
- [x] Ranking do dashboard com piso, limiar e top 10 como hoje
- [x] Série do modal com o mesmo formato e o pico batendo com o ranking
- [x] Nenhuma chamada ao `FlowRepository`
- [x] Gate quick + este arquivo passam (21 testes; sensor: 9/9 defeitos pegos). O 404 vale também para o ranking e a série; a indefinida sai sem fechamento (AD-008); `evento`, portas e destino ficam vazios (a base não guarda o evento cru e a tela não os usa)

**Tests**: unit | **Gate**: quick
**Commit**: `feat(busca): add database-backed flow service`

---

### T13: Rotas escolhem a fonte ✅ (2026-12-09)

**What**: `get_fonte_busca` nas rotas de flows e respostas 503/504.
**Where**: `app/api/routes/flows.py`, `tests/test_rotas_base.py`
**Depends on**: T12
**Reuses**: `get_flow_service`, tratamento de erro atual das rotas
**Requirement**: BASE-14, BASE-10, BASE-12

**Done when**:

- [x] `PLOG_BUSCA_FONTE=base` → `/flows`, `/flows/anomalias`, `/flows/anomalias/serie` usam o serviço novo
- [x] `PLOG_BUSCA_FONTE=nfdump` → serviço antigo, e os testes antigos seguem verdes sem alteração
- [x] `BaseIndisponivelError` → 503; `ConsultaGrandeError` → 504; `FlowNotFoundError` → 404; sem token → 401
- [x] Gate full passa (21 testes; sensor: 5/5 defeitos pegos). O login passou a vir antes do serviço nas três rotas (sem token é 401 antes de tocar a base); base sem URL configurada responde 503; o tratamento de erro das três rotas virou uma função só (`_executar`)

**Tests**: integration | **Gate**: full
**Commit**: `feat(api): route flow queries to the session database`

---

### T14: Retenção

**What**: `limpar` no repositório e o comando `python -m app.coletor limpar`.
**Where**: `app/repositories/sessao_repository.py`, `app/coletor/__main__.py`, `tests/integracao/test_retencao.py`
**Depends on**: T8
**Reuses**: CLI do T9
**Requirement**: BASE-15

**Done when**:

- [ ] Fechadas há 13 meses apagadas; fechadas há 11 meses e aberta há 14 meses ficam
- [ ] Parcial antiga também sai (tem fechamento)
- [ ] Log com quantidade e data de corte
- [ ] Gate full passa

**Tests**: integration | **Gate**: full
**Commit**: `feat(coletor): add 12-month retention cleanup`

---

### T15: Estado do coletor

**What**: `status()` no repositório, `GET /api/coletor/status` (admin) e `python -m app.coletor status`.
**Where**: `app/repositories/sessao_repository.py`, `app/api/routes/coletor.py`, `main.py` (inclui a rota), `app/schemas/coletor.py`, `tests/test_rotas_coletor.py`, `tests/integracao/test_status.py`
**Depends on**: T9
**Reuses**: `verificar_admin`
**Requirement**: BASE-16

**Done when**:

- [ ] Resposta com os campos do design; `atrasado` verdadeiro acima de `COLETOR_ATRASO_MAX_MIN`
- [ ] Arquivos `falhou` listados com erro e tentativas
- [ ] `carga_inicial_concluida` verdadeiro após um ciclo com 0 pendentes
- [ ] Não admin → 403; sem token → 401
- [ ] Gate full passa

**Tests**: integration | **Gate**: full
**Commit**: `feat(api): add collector status endpoint`

---

### T16: Deploy e documentação

**What**: Units do systemd, passo a passo do PostgreSQL e da virada de fonte, STATE atualizado.
**Where**: `deploy/plog-coletor.service`, `deploy/plog-coletor.timer`, `deploy/plog-limpeza.service`, `deploy/plog-limpeza.timer`, `README.md`, `.specs/STATE.md`
**Depends on**: T9, T14, T15
**Requirement**: BASE-09, BASE-15, BASE-16

**Done when**:

- [ ] Timer do coletor a cada 2 min (`oneshot`), limpeza diária às 03:30, mesmo `EnvironmentFile` da API
- [ ] README: instalar PostgreSQL ≥ 14, criar banco e usuário de permissão mínima, `CREATE EXTENSION btree_gist`, migrar, ligar os timers, acompanhar a carga inicial pelo status, só então `PLOG_BUSCA_FONTE=base` e reiniciar a API (AD-003)
- [ ] Variáveis novas na seção de configuração

**Tests**: none | **Gate**: build
**Commit**: `docs(deploy): add collector units and postgres setup`

---

### T17: Tela mostra a atualização da base

**What**: "Base atualizada até", aviso de período não processado e selo "aberta até".
**Where**: `static/script.js`, `static/plog.html`, `static/style.css`
**Depends on**: T13
**Requirement**: BASE-17

**Done when**:

- [ ] "Base atualizada até <data e hora>" junto do resultado
- [ ] Aviso em texto quando `aviso` vem preenchido
- [ ] Selo da aberta diz "aberta até <data>"
- [ ] Conferido no navegador com payload sintético nos dois temas, com print

**Tests**: manual (matriz: frontend sem harness) | **Gate**: build
**Commit**: `feat(ui): show session database freshness`

---

## Parallel Execution Map

```
Fase 0:  T0
Fase 1:  T1 ──→ T2
Fase 2:  T1 pronto:
           ├── T3 [P] ──→ T4
           ├── T5 [P]
           └── T6 [P]
Fase 3:  T7 (T0, T1) ; T8 (T2, T4) ; T9 (T7, T8)
Fase 4:  T10 (T2, T5) ──→ T11 (+T6) ──→ T12 ──→ T13
Fase 5:  T14 (T8) ; T15 (T9) ; T16 (T9, T14, T15)
Fase 6:  T17 (T13)
Fim:     Verifier (automático)
```

T8–T11, T14 e T15 usam o banco compartilhado: rodam em sequência, mesmo sem dependência de código.

---

## Task Granularity Check

| Tarefa | Escopo | Status |
| ------ | ------ | ------ |
| T0 | 1 levantamento | ✅ |
| T1 | Dependências + config (coesos) | ⚠️ OK, coeso |
| T2 | Engine + migração + fixture (o schema não é testável sem os três) | ⚠️ OK, coeso |
| T3 | 2 funções puras | ✅ |
| T4 | 1 função | ✅ |
| T5 | 1 função | ✅ |
| T6 | 3 funções puras do mesmo assunto | ⚠️ OK, coeso |
| T7 | 1 módulo (2 implementações da mesma interface) | ✅ |
| T8 | Métodos de gravação de 1 repositório | ✅ |
| T9 | 1 ciclo + seu comando | ✅ |
| T10 | Consultas de busca de 1 repositório | ✅ |
| T11 | 2 consultas | ✅ |
| T12 | 1 serviço (+2 campos de schema que ele preenche) | ✅ |
| T13 | 1 dependência de rota | ✅ |
| T14 | 1 método + 1 comando | ✅ |
| T15 | 1 endpoint (+ método e comando que ele expõe) | ⚠️ OK, coeso |
| T16 | Arquivos de deploy/docs | ✅ |
| T17 | 1 trecho de tela | ✅ |

## Diagram-Definition Cross-Check

| Tarefa | Depends on (corpo) | Diagrama | Status |
| ------ | ------------------ | -------- | ------ |
| T0 | — | — | ✅ |
| T1 | — | — | ✅ |
| T2 | T1 | T1 → T2 | ✅ |
| T3 | T1 | T1 → T3 | ✅ |
| T4 | T3 | T3 → T4 | ✅ |
| T5 | T1 | T1 → T5 | ✅ |
| T6 | T1 | T1 → T6 | ✅ |
| T7 | T0, T1 | T0, T1 → T7 | ✅ |
| T8 | T2, T4 | T2, T4 → T8 | ✅ |
| T9 | T7, T8 | T7, T8 → T9 | ✅ |
| T10 | T2, T5 | T2, T5 → T10 | ✅ |
| T11 | T6, T10 | T6, T10 → T11 | ✅ |
| T12 | T10, T11 | T10, T11 → T12 | ✅ |
| T13 | T12 | T12 → T13 | ✅ |
| T14 | T8 | T8 → T14 | ✅ |
| T15 | T9 | T9 → T15 | ✅ |
| T16 | T9, T14, T15 | T9, T14, T15 → T16 | ✅ |
| T17 | T13 | T13 → T17 | ✅ |

T3, T5 e T6 (`[P]`) não dependem entre si. ✅

## Test Co-location Validation

| Tarefa | Camada | Matriz exige | Tarefa diz | Status |
| ------ | ------ | ------------ | ---------- | ------ |
| T0 | levantamento | none | none | ✅ |
| T1 | config | unit | unit | ✅ |
| T2 | migrações | integration | integration | ✅ |
| T3 | lógica pura | unit | unit | ✅ |
| T4 | lógica pura | unit | unit | ✅ |
| T5 | lógica pura | unit | unit | ✅ |
| T6 | lógica pura | unit | unit | ✅ |
| T7 | fonte | unit | unit | ✅ |
| T8 | repositório | integration | integration | ✅ |
| T9 | ciclo | integration | integration | ✅ |
| T10 | repositório | integration | integration | ✅ |
| T11 | repositório | integration | integration | ✅ |
| T12 | serviço | unit | unit | ✅ |
| T13 | rotas | integration | integration | ✅ |
| T14 | repositório + CLI | integration | integration | ✅ |
| T15 | repositório + rota | integration | integration | ✅ |
| T16 | deploy/docs | none | none | ✅ |
| T17 | frontend | manual | manual | ✅ |
