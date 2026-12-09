# PLOG — Project State

Memória do projeto para desenvolvimento spec-driven. Duas seções:
- **Decisions**: decisões arquiteturais duradouras (AD-NNN), escritas na fase Design.
- **Handoff**: snapshot do trabalho em andamento, atualizado ao pausar/encerrar sessão.

---

## Decisions

| ID     | Decisão | Contexto / Racional | Data |
| ------ | ------- | ------------------- | ---- |
| AD-001 | Busca de flows por intervalo de datas itera dia a dia; dias sem dados são ignorados e a consulta só falha (`FlowNotFoundError`) se **nenhum** dia do intervalo tiver dados. Consulta de um único dia sem dados continua falhando. | Feature `busca-intervalo-datas` (commit `a37179b`). Evita que um dia vazio no meio do intervalo zere o resultado. | 2026-07-15 |
| AD-002 | Testes automatizados rodam no virtualenv do Poetry (`plog-v2-*`), que contém as dependências do app. `pytest`/`pytest-cov`/`httpx` (de `requirements-dev.txt`) foram instalados nesse venv. | Python base do sistema não tem as libs do app; venv do Poetry não vinha com pytest. | 2026-07-15 |
| AD-003 | Todo deploy que altera código Python exige **restart do processo**. `StaticFiles` serve o frontend lido do disco a cada request, mas as rotas ficam em memória desde o boot: sem restart, JS novo + rota antiga = parâmetro novo ignorado em silêncio (resultado errado, sem erro). | Diagnosticado no bug de `data_fim`; vale igualmente para `protocolo` e para as sessões NAT. | 2026-07-20 |
| AD-004 | Sessões NAT são correlacionadas **em memória** (sem banco): create+delete da mesma chave `(roteador, origem, ip_nat, pblock_start, pblock_size)` — sem `proto` — pareados por **pilha cronológica (LIFO)**. `total` passa a contar sessões, não eventos (campo `eventos` preserva a contagem crua). Eventos sem chave completa viram sessão "indefinida". | Feature `sessoes-nat`. A pilha impede que a realocação de um bloco atribua tráfego ao assinante errado; o banco só agregaria custo e uma 2ª fonte de verdade. | 2026-07-21 |
| AD-005 | Sessões abertas (create sem delete na janela) são resolvidas por **consulta filtrada ao nfdump** (dia seguinte → hoje), não relendo dias inteiros. Expressão `(src ip <origem> and src nat ip <nat>)` por allowlist + `shlex.quote`; o bloco é casado em Python (o nfdump 1.7.8 **não** filtra `pblock`). Desligável por `PLOG_NAT_LOOKAHEAD`. **Sintaxe confirmada no servidor real (nfdump 1.7.8) e validada end-to-end em 2026-07-21.** | Alocações duram até 6 meses; reler 180 dias seria inviável. O pushdown escala com o que casa o filtro, não com o volume (~200 mil/dia). | 2026-07-21 |
| AD-006 | Anomalia de blocos por IP local: agrega as sessões correlacionadas por `origem` e conta, por protocolo e no total, **blocos abertos** e **pico de concorrência** (varredura sobre `[abertura, fechamento]`, abertos estendidos até um sentinela; fecha antes de abre no empate). Lista IPs com pico/abertos ≥ limiar (`PLOG_ANOMALIA_LIMIAR`, default 6 ≈ 2×o normal de 1/proto). Reusa `_coletar_sessoes` (mesma passada da tabela/resumo); indefinidas não contam como bloco. O ranking (top 10) vai **embutido na resposta de `/flows`** (`anomalias`) e aparece como uma **section no dashboard da consulta** a cada busca — não é aba separada. O endpoint `GET /api/flows/anomalias` segue existindo para consumo por API. | Muitos blocos simultâneos por IP local = possível sub-provedor / NAT atrás de NAT. Pico (concorrência) separa uso pesado momentâneo de churn; é mapa de calor para investigação, não veredito. | 2026-07-21 |
| AD-007 | Sessões NAT passam a ser **persistidas em PostgreSQL** por um coletor contínuo (servidor do PLog, SSH + nfdump existente): `create` grava a sessão aberta, `delete` fecha a de abertura mais recente da mesma chave (LIFO). A linha **não é apagada ao fechar**: fica como histórico por 12 meses (`PLOG_RETENCAO_MESES`); abertas nunca são apagadas. A busca lê a base e retorna as sessões ativas em algum momento da janela. **Substitui a parte "sem banco" do AD-004 e o lookahead/lookbehind do AD-005** (que ficam atrás de `PLOG_BUSCA_FONTE=nfdump` até a carga inicial terminar). Usuários seguem no SQLite. | Alocações duram até 6 meses e o lookahead/lookbehind olha só 3 dias: bloco aberto antes da janela, sem evento dentro dela, não aparecia na busca. O AD-004 recusou um banco *por consulta*; uma base contínua é outra coisa e resolve a idade da alocação. Feature `base-sessoes`. | 2026-12-09 |
| AD-008 | Sessão **indefinida** é gravada como um instante: `fechamento = abertura` (antes: fechamento vazio). Na exibição continua sem fechamento e sem duração; indefinida sem horário legível fica fora da busca. | Com fechamento vazio, `periodo` iria até o infinito e a indefinida apareceria em toda janela posterior; tratá-la à parte exigiria uma condição fora do índice GiST (varredura de ~36 mi de linhas) e a retenção, que apaga por `fechamento`, nunca a removeria. Achado da T4, decidido na T10 (feature `base-sessoes`). | 2026-12-09 |

---

## Handoff

**Feature:** base-sessoes
**Fase:** Execute. T0 feita (`arquivos-nfcapd.md`): nomes, rotação de 5 min, carimbo = início, horas `00`–`23`, `t_event` sem fuso em −03. Achado: arquivos vizinhos se cruzam ~1 s → regra da parcial vizinha (Coletor AC14, folga 60 s).
**Concluído:** diagnóstico (o lookahead/lookbehind de 3 dias não alcança alocações de até 6 meses), quatro decisões de desenho (PostgreSQL, coletor no servidor do PLog, carga inicial completa, mesma tela com regra de sobreposição) e AD-007.
**Concluído também:** T1 (dcd0709): SQLAlchemy 2 + psycopg 3 e as 8 variáveis novas; suíte 154 passam + 7 falhas antigas.
**Concluído também:** T2 (9564770): engine, `alembic_sessoes`, migração `0001_base_sessoes`, fixture `banco_sessoes`; suíte 162 passam + 7 falhas antigas. **Fase 1 fechada.**
**Concluído também:** Fase 2: T3 (bf6be58) campos da sessão, T5 (87ddca0) trechos da janela, T6 (72eb734) concorrência, T4 (f580862) pareamento LIFO com parcial vizinha (9/9 defeitos injetados pegos).
**Concluído também:** Fase 3: T7 (2283df6) fontes local e SSH, T8 (2384003) repositório de gravação, T9 (6604bab) ciclo e `python -m app.coletor coletar`. O coletor funciona de ponta a ponta com a fonte local.
**Concluído também:** Fase 4: AD-008 (0f1fbac, indefinida gravada como instante), T10 (f12481e) busca/resumo/cobertura, T11 (ea22953) anomalias e série em SQL, T12 (000f778) `BaseSessoesService`, T13 (8ca9c03) rotas escolhem a fonte por `PLOG_BUSCA_FONTE`. A busca na base funciona de ponta a ponta nos testes.
**Atenção para o deploy (T16):** `PLOG_BUSCA_FONTE` tem padrão `base`; subir com `nfdump` até a carga inicial terminar, senão a busca responde 404 (base vazia) ou 503 (sem URL).
**Próximo passo:** Fase 5 (T14 retenção, T15 estado do coletor, T16 deploy e documentação); depois a Fase 6 (T17, a tela mostra a atualização da base). Testes `postgres`: contêiner `plog-sessoes-teste` (127.0.0.1:55432, `postgres:16-alpine`), `PLOG_TEST_SESSOES_DATABASE_URL=postgresql+psycopg://plog:plog-teste@127.0.0.1:55432/plog_sessoes_teste`.
**Ramo no GitHub:** `feat/base-sessoes`, sem PR. Detalhes operacionais que não vão para o repositório público ficam numa nota local, fora do Git.
**Lições:** camada ativada em 2026-12-09 (`.specs/LESSONS.md`, via `scripts/lessons.py` da skill); 7 lições das validações antigas, 1 confirmada (L-005, UI sem harness JS).
**Blockers / dívidas conhecidas:** `tests/test_api.py` com 7 falhas 401; divergência de URL `db.py` × `alembic.ini`; PostgreSQL ainda não instalado no servidor.
