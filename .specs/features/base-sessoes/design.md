# Base de Sessões NAT — Design

**Spec**: `.specs/features/base-sessoes/spec.md`
**Context**: `.specs/features/base-sessoes/context.md`
**Status**: Approved (2026-12-09)

Decisões ativas respeitadas: AD-001 (dias sem dados não derrubam intervalo), AD-003 (restart
após deploy), AD-006 (definição de pico/abertos), AD-007 (base persistente; substitui parte do
AD-004 e o AD-005). O pareamento LIFO por chave do AD-004 **continua** — só muda de lugar.

---

## Architecture Overview

Dois caminhos independentes, ligados só pelo banco:

```mermaid
graph TD
    T[systemd timer, a cada 2 min] --> C[Coletor: python -m app.coletor coletar]
    C -->|SSH: listar dia/hora| F[(Servidor de flows: nfcapd)]
    C -->|SSH: nfdump -r arquivo -o json| F
    C --> P[planejar: pareamento LIFO puro]
    P --> R[SessaoRepository]
    R --> DB[(PostgreSQL: sessoes, arquivos)]
    L[timer diário] --> LM[python -m app.coletor limpar] --> R

    U[Tela / API /flows] --> RT{PLOG_BUSCA_FONTE}
    RT -->|base| BS[BaseSessoesService] --> R
    RT -->|nfdump| FS[FlowService antigo] --> FR[FlowRepository SSH]
    A[/api/coletor/status, admin/] --> R
```

**Coletor, por arquivo, numa transação:**

1. Lê o arquivo com `nfdump -r <arquivo> -o json` (um `exec_command` por arquivo, conexão SSH reaproveitada no ciclo).
2. Anota cada evento (classe, chave, horário) com as primitivas já existentes e ordena por horário real.
3. Busca no banco, de uma vez, as sessões **abertas** das chaves que aparecem nos `delete` do arquivo (`SELECT … FOR UPDATE`).
4. `planejar()` — função pura — roda a pilha LIFO semeada com essas abertas e devolve um plano: sessões novas (já fechadas se o par estiver no mesmo arquivo), fechamentos de sessões antigas, parciais e indefinidas.
5. Grava o plano em lote e registra o arquivo como processado. `COMMIT`.

**Busca:** monta os trechos da janela (dias × horas), consulta por sobreposição de intervalo
com índice GiST, pagina e agrega no banco. Nenhum SSH.

### Abordagens consideradas

| Abordagem | Como | Por que não / por que sim |
| --------- | ---- | ------------------------- |
| **A. Sessões, pareamento em lote por arquivo (escolhida)** | Pareamento em Python (pilha), uma leitura das abertas e uma gravação em lote por arquivo | Reusa a lógica testada do `nat_session.py`; ~700 eventos por arquivo viram 3–4 comandos SQL; a carga inicial de meses cabe em horas |
| B. Guardar todos os eventos crus e montar as sessões em SQL (window functions) | Tabela de eventos (~73 milhões/ano) + visão materializada | Dobra o volume, a lógica de pareamento vira SQL difícil de testar e a spec deixou eventos crus fora do escopo |
| C. Sessões, um comando SQL por evento | `INSERT` no create, `UPDATE … LIMIT 1` no delete | Simples, mas ~36 milhões de idas ao banco na carga inicial (dias em vez de horas) |

---

## Code Reuse Analysis

### Existing Components to Leverage

| Componente | Local | Como usar |
| ---------- | ----- | --------- |
| `classificar_evento`, `chave_sessao`, `timestamp_evento` | `app/parsers/nat_session.py` | Anotação dos eventos no coletor, sem mudança |
| Pilha LIFO de `correlacionar` | `app/parsers/nat_session.py:126` | Mesma regra em `planejar`, agora semeada com as abertas do banco |
| `_port_block_limits`, `_protocol_name`, `_first_value` | `app/parsers/pcap_parser.py` | `bloco_fim` e protocolo gravados na sessão |
| Regra de protocolo preferido | `flow_service._protocolo_da_sessao` | Movida para função pura reutilizável; aplicada ao abrir e ao fechar |
| `formatar_duracao` | `nat_session.py` | Montagem do `FlowSession` a partir da linha do banco |
| `_connect`, `_exec_nfdump`, `_parse_nfdump_json` | `app/repositories/flow_repository.py` | Fonte SSH do coletor (listagem SFTP + `nfdump -r`) |
| `_run_local_nfdump`, modo `FLOW_LOCAL_PATH` | `flow_repository.py:225` | Fonte local do coletor (desenvolvimento e testes) |
| `FlowQuery` (validações, `dias()`, `horas()`) | `app/schemas/flow.py` | Entrada da busca, sem mudança |
| `FlowResponse`, `FlowSession`, `FlowResumo`, `AnomaliaResponse`, `SerieResponse` | `app/schemas/flow.py` | Mesmo contrato; acrescenta `base_atualizada_ate` e `aviso` |
| `_pico_concorrencia`, `_reamostrar_serie`, montagem da série | `flow_service.py` | Extraídos para funções puras usadas pelos dois serviços |
| `verificar_admin` | `app/core/security.py:87` | Protege `/api/coletor/status` |

### Integration Points

| Sistema | Como conecta |
| ------- | ------------ |
| Rotas `/flows`, `/flows/anomalias`, `/flows/anomalias/serie` | `get_flow_service` devolve `BaseSessoesService` ou `FlowService` conforme `PLOG_BUSCA_FONTE`; as rotas não mudam |
| Banco de usuários (SQLite) | Intocado; o PostgreSQL tem engine, URL e migrações próprias |
| Servidor de flows | Mesmo usuário SSH, chave e `known_hosts` do PLog |
| Frontend | `script.js` lê `base_atualizada_ate` e `aviso`; o selo usa "aberta até" |

---

## Components

### Fonte de arquivos

- **Purpose**: listar os arquivos `nfcapd` fechados e ler os eventos de um deles.
- **Location**: `app/coletor/fonte.py`
- **Interfaces**:
  - `listar(desde: Optional[datetime]) -> List[ArquivoNfcapd]` — arquivos com carimbo ≥ `desde` (ou todos), em ordem cronológica; ignora `*.current.*` e nomes fora de `^<prefixo>\.\d{12}$`.
  - `ler(arquivo: ArquivoNfcapd) -> List[Dict]` — eventos crus do arquivo.
  - `ArquivoNfcapd(caminho: str, carimbo: datetime)` — carimbo vem do nome (`AAAAMMDDhhmm`) e marca o **início** do intervalo de 5 min (T0).
- **Implementações**: `FonteSSH` (SFTP `listdir` em `<base>/<AAAA-MM-DD>/<hh>`, horas com dois dígitos `00`–`23`; `nfdump -r`), `FonteLocal` (mesma árvore num diretório local; aceita `nfcapd.AAAAMMDDhhmm.json` para testes).
- **Dependencies**: `config`, paramiko.
- **Reuses**: `FlowRepository._connect/_exec_nfdump/_parse_nfdump_json/_run_local_nfdump`.
- **Erros**: queda de conexão → `FonteIndisponivelError` (não conta tentativa); nfdump com saída ≠ 0 ou JSON inválido naquele arquivo → `ArquivoIlegivelError` (conta tentativa).

### Pareamento

- **Purpose**: transformar os eventos de um arquivo, mais as sessões abertas do banco, num plano de gravação.
- **Location**: `app/coletor/pareamento.py` (puro, sem I/O)
- **Interfaces**:
  - `planejar(eventos: List[Dict], abertas: Dict[ChaveSessao, List[SessaoAberta]]) -> Plano`
  - `SessaoAberta(id: int, abertura: datetime, protocolo: str)`
  - `Plano(novas: List[NovaSessao], fechamentos: List[Fechamento], contagem: Contagem)`
  - `NovaSessao(chave, status, abertura, fechamento, protocolo, parcial)`; `Fechamento(id, fechamento, protocolo)`
- **Regra**: eventos em ordem `(horário, índice)`; `create` empilha; `delete` fecha, entre as abertas da chave com `abertura ≤ horário`, a de abertura mais recente (antigas do banco e novas do arquivo na mesma pilha); sem candidata → nova parcial; não pareável → nova indefinida.
- **Parcial vizinha (AC14)**: antes de empilhar um `create`, procura entre as parciais da chave (do banco, recebidas em `parciais`, e as criadas no próprio arquivo) uma com `create.horário ≤ fechamento ≤ create.horário + folga`; se houver, e nenhuma aberta da chave estiver nesse intervalo, completa essa parcial (`Completar(id, abertura)`) em vez de abrir. Motivo: arquivos vizinhos se cruzam ~1 s (T0), e um `delete` processado antes do seu `create` deixaria uma aberta fantasma.
- **Assinatura**: `planejar(eventos, abertas, parciais, folga)`; o `Plano` ganha `completar: List[Completar]`.
- **Reuses**: primitivas do `nat_session.py`, `_port_block_limits`, regra de protocolo preferido.

### SessaoRepository

- **Purpose**: único lugar que fala com o PostgreSQL das sessões.
- **Location**: `app/repositories/sessao_repository.py`; engine em `app/database/sessoes.py`.
- **Interfaces (coletor)**:
  - `trava_coletor() -> ContextManager[bool]` — `pg_try_advisory_lock`; `False` se outro coletor roda.
  - `pendentes(arquivos: List[ArquivoNfcapd]) -> List[ArquivoNfcapd]` — tira os já `processado` e os `falhou`.
  - `ultimo_carimbo() -> Optional[datetime]`
  - `abertas_por_chaves(chaves) -> Dict[ChaveSessao, List[SessaoAberta]]` — com `FOR UPDATE`.
  - `parciais_recentes(chaves, desde: datetime) -> Dict[ChaveSessao, List[SessaoParcial]]` — parciais das chaves dos `create` do arquivo com `fechamento ≥ desde` (`desde` = menor horário de create do arquivo), com `FOR UPDATE`.
  - `aplicar(arquivo, plano, duracao_ms) -> None` — insere/atualiza em lote e registra o arquivo, na transação corrente.
  - `registrar_tentativa(arquivo, erro) -> str` — transação própria; devolve `erro` ou `falhou` (3ª).
  - `limpar(antes_de: datetime) -> int`
- **Interfaces (busca)**:
  - `cobertura() -> Cobertura(inicio, fim)` — menor carimbo processado e `base_atualizada_ate`.
  - `buscar(filtro: FiltroBase, offset, limite) -> (List[LinhaSessao], total)`
  - `resumo(filtro) -> FlowResumo`
  - `anomalias(filtro, piso) -> List[LinhaAnomalia]` — pico e abertos por origem × protocolo, em SQL.
  - `intervalos_da_origem(filtro, ip) -> List[(abertura, fechamento, protocolo)]` — série do modal.
  - `status() -> StatusColetor`
- **Dependencies**: SQLAlchemy 2 Core + `psycopg[binary]` 3.

### Janela

- **Purpose**: converter `FlowQuery` (dias × horas) nos trechos de tempo consultados.
- **Location**: `app/services/janela.py` (puro)
- **Interfaces**: `trechos(query: FlowQuery) -> List[Tuple[datetime, datetime]]` — `[início, fim)`, unidos quando encostam (dia inteiro em N dias vira um trecho só). Faixa 22→2 = `[d 00:00, d 03:00)` e `[d 22:00, d+1 00:00)`, igual às pastas lidas hoje.

### BaseSessoesService

- **Purpose**: mesma interface pública do `FlowService` (`buscar_flows`, `detectar_anomalias`, `serie_ip`), lendo a base.
- **Location**: `app/services/base_service.py`
- **Regras**:
  - 404 se todos os trechos estão antes de `cobertura.inicio` ou depois de `cobertura.fim`.
  - `aviso` quando o último trecho termina depois de `cobertura.fim`.
  - `base_atualizada_ate` sempre presente; `verificado_ate` das abertas recebe o mesmo valor (compatível com o selo atual até o P3 trocar o texto).
- **Reuses**: `FlowResponse` e afins, funções puras de pico/série extraídas do `FlowService`.

### CLI do coletor

- **Location**: `app/coletor/__main__.py`
- **Comandos**: `coletar [--max-arquivos N]` (um ciclo; sai 0 sem trabalho), `limpar`, `status` (imprime o mesmo do endpoint).
- **Ciclo `coletar`**: trava → `listar(desde = dia do último carimbo, ou tudo se vazio)` → `pendentes` → para cada arquivo em ordem: ler, `abertas_por_chaves`, `planejar`, `aplicar`, commit, log; no primeiro `ArquivoIlegivelError`: rollback, `registrar_tentativa`, encerra o ciclo; se a tentativa virou `falhou`, o próximo ciclo segue adiante; `FonteIndisponivelError` ou queda do banco: rollback e encerra sem contar tentativa.
- **Carga inicial**: o mesmo ciclo com o banco vazio. `--max-arquivos` (padrão 2000 por execução) mantém cada execução curta; o timer chama de novo até zerar.

### Endpoint de status

- **Location**: `app/api/routes/coletor.py`, `GET /api/coletor/status`, `Depends(verificar_admin)`.
- **Resposta**: `{arquivo_mais_antigo, arquivo_mais_recente, base_atualizada_ate, atraso_minutos, atrasado, pendentes, falhas: [{caminho, erro, tentativas}], carga_inicial_concluida}`. `pendentes` vem de uma listagem SSH do dia atual e do anterior (barata); `carga_inicial_concluida` = algum ciclo já terminou sem arquivos pendentes (tabela `coletor_ciclos`).

### Deploy

- `deploy/plog-coletor.service` + `.timer` (`OnUnitActiveSec=2min`, `Type=oneshot`, usuário do PLog, `EnvironmentFile` igual ao da API).
- `deploy/plog-limpeza.service` + `.timer` (diário, 03:30).
- `alembic_sessoes.ini` + `alembic_sessoes/` — migrações só do PostgreSQL (`alembic -c alembic_sessoes.ini upgrade head`).

---

## Data Models

```sql
CREATE EXTENSION IF NOT EXISTS btree_gist;   -- GiST com inet/int junto de range

CREATE TABLE arquivos (
    id            serial PRIMARY KEY,
    caminho       text NOT NULL UNIQUE,
    carimbo       timestamp NOT NULL,             -- do nome do arquivo
    status        text NOT NULL CHECK (status IN ('processado','erro','falhou')),
    tentativas    smallint NOT NULL DEFAULT 0,
    erro          text,
    eventos       integer, creates integer, deletes integer,
    parciais      integer, indefinidos integer,
    duracao_ms    integer,
    atualizado_em timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX arquivos_carimbo ON arquivos (carimbo) WHERE status = 'processado';

CREATE TABLE coletor_ciclos (                     -- uma linha por execução do coletor
    id          serial PRIMARY KEY,
    inicio      timestamptz NOT NULL,
    fim         timestamptz,
    processados integer NOT NULL DEFAULT 0,
    pendentes   integer,                          -- ao terminar; 0 = alcançou o presente
    erro        text
);

CREATE TABLE sessoes (
    id                 bigserial PRIMARY KEY,
    status             text NOT NULL CHECK (status IN ('aberta','fechada','indefinida')),
    roteador           inet,
    origem             inet,
    ip_nat             inet,
    bloco_inicio       integer,
    bloco_tamanho      integer,
    bloco_fim          integer,                   -- _port_block_limits; = inicio se ausente
    protocolo          text NOT NULL DEFAULT '',  -- já com a regra do protocolo preferido
    abertura           timestamp,                 -- vazia só na parcial
    fechamento         timestamp,                 -- vazia na aberta; = abertura na indefinida (AD-008)
    parcial            boolean NOT NULL DEFAULT false,
    arquivo_abertura   integer REFERENCES arquivos(id),
    arquivo_fechamento integer REFERENCES arquivos(id),
    periodo  tsrange   GENERATED ALWAYS AS (
        tsrange(coalesce(abertura, '-infinity'), coalesce(fechamento, 'infinity'), '[]')) STORED,
    bloco    int4range GENERATED ALWAYS AS (
        int4range(bloco_inicio, coalesce(bloco_fim, bloco_inicio), '[]')) STORED,
    CHECK (fechamento IS NULL OR abertura IS NULL OR abertura <= fechamento)
);

-- Ofício: IP público + porta + instante
CREATE INDEX sessoes_nat   ON sessoes USING gist (ip_nat, bloco, periodo);
-- Busca pelo assinante (IP interno)
CREATE INDEX sessoes_orig  ON sessoes USING gist (origem, periodo);
-- Janela sem IP (e filtro por roteador, que tem poucos valores)
CREATE INDEX sessoes_per   ON sessoes USING gist (periodo);
-- Pareamento do coletor: só as abertas (pequeno)
CREATE INDEX sessoes_abert ON sessoes (roteador, origem, ip_nat, bloco_inicio, bloco_tamanho, abertura)
    WHERE status = 'aberta';
-- Retenção
CREATE INDEX sessoes_fech  ON sessoes (fechamento) WHERE fechamento IS NOT NULL;
```

**Por que `'[]'` (fechado nos dois lados):** uma sessão de 0 s (`abertura = fechamento`) com
`'[)'` vira um intervalo vazio, que nunca se sobrepõe a nada — sumiria da busca. Com `'[]'`, a
sessão `[a, f]` casa a janela `[i, e)` exatamente quando `a < e` e `f ≥ i` (spec, Busca AC2).

**Consulta da busca (esboço):**

```sql
SELECT … FROM sessoes
WHERE (periodo && tsrange(:i1, :e1, '[)') OR periodo && tsrange(:i2, :e2, '[)') …)
  AND (:ip IS NULL OR origem = :ip OR ip_nat = :ip OR roteador = :ip)
  AND (:porta IS NULL OR bloco @> :porta)
  AND (:protocolos IS NULL OR protocolo = ANY(:protocolos))
  AND (:estados IS NULL OR status = ANY(:estados))
ORDER BY coalesce(abertura, fechamento), id
LIMIT :limite OFFSET :offset;
```

**Anomalias em SQL:** cada sessão (não indefinida, com abertura) é recortada a cada trecho da
janela (`greatest(abertura, i)`, `least(coalesce(fechamento, e), e)`); vira duas bordas (+1, −1,
com −1 antes de +1 no empate, como o `_pico_concorrencia`); uma soma acumulada por
`(origem, protocolo)` e outra por `origem` dão os picos; `abertas` = `count(*) FILTER (WHERE
status = 'aberta')`. O Python só aplica limiar, piso e top N sobre poucas linhas por IP.

> Diferença intencional: hoje o pico considera os intervalos inteiros das sessões achadas; aqui
> é recortado à janela, que é a definição do AD-006 ("pico de concorrência **na janela**"). Sem
> o recorte, uma sessão aberta meses antes inflaria picos fora do período consultado.

**Volume esperado:** ~100 mil sessões/dia; ~36 milhões de linhas e ~8–10 GB com índices em 12
meses (estimativa, a medir após 1 semana de carga).

---

## Error Handling Strategy

| Cenário | Tratamento | O que o usuário vê |
| ------- | ---------- | ------------------ |
| Servidor de flows fora (SSH) | Coletor: rollback, encerra o ciclo, não conta tentativa | Status: atraso crescendo; após 30 min, `atrasado` |
| nfdump falha / JSON inválido num arquivo | Rollback do arquivo, `tentativas+1`; na 3ª, `falhou` e o coletor segue | Status lista o arquivo com o erro |
| PostgreSQL fora (coletor) | Rollback, encerra; systemd tenta no próximo timer | Status indisponível; busca 503 |
| PostgreSQL fora (busca) | `BaseIndisponivelError` → **503** "Base de sessões indisponível" | Mensagem clara, nunca lista vazia |
| Janela fora da cobertura | `FlowNotFoundError` → 404 "sem dados processados para o período" | Mesma mensagem de "sem dados" de hoje |
| Janela passa de `base_atualizada_ate` | 200 com `aviso` | Aviso em texto junto do resultado |
| Dois coletores ao mesmo tempo | O segundo não pega a trava e sai 0 | Nada |
| Consulta pesada (366 dias, sem IP) | `statement_timeout` (`PLOG_BUSCA_TIMEOUT_S`, padrão 60) → 504 "consulta grande demais, restrinja o período ou informe um IP" | Mensagem explicando |
| `PLOG_RETENCAO_MESES` < 12 | Config recusa subir (API e coletor) | Erro no log do systemd |

---

## Risks & Concerns

| Concern | Location | Impact | Mitigation |
| ------- | -------- | ------ | ---------- |
| ~~Nome e rotação dos arquivos não confirmados~~ | servidor de flows | — | **Resolvido na T0** (`arquivos-nfcapd.md`): `nfcapd.AAAAMMDDhhmm`, 5 min, carimbo = início, horas `00`–`23` |
| Arquivos vizinhos se cruzam ~1 s (o arquivo segue a chegada, não o `t_event`) | coletor | `delete` processado antes do seu `create` → aberta fantasma para sempre | Regra da parcial vizinha (AC14) com `PLOG_COLETOR_FOLGA_S`; teste dedicado na T4 e no ciclo (T9) |
| Conexão SSH frequente ao servidor de flows: o coletor conecta a cada 2 min | `flow_repository.py`; `.env` de produção | Conexão automática e recorrente entre os servidores | Revisar a configuração SSH do coletor em produção antes de ligar o timer; passo a passo no README (T16) |
| ~~Fuso dos horários~~ | `nat_session.py:93` | — | **Resolvido na T0**: `t_event` sem fuso, servidores em `America/Sao_Paulo`; mantém-se um teste com horário com offset para o caso de o nfdump mudar |
| PostgreSQL ainda não existe no servidor; versão e SO desconhecidos | servidor do PLog | Bloqueia o deploy | Exige PostgreSQL ≥ 14 (colunas geradas, `btree_gist`); `CREATE EXTENSION` feito uma vez por superusuário; passo a passo no README |
| `get_flow_service` instancia o serviço a cada request sem injeção de config | `routes/flows.py:30` | Testes da fonte `base` precisariam de monkeypatch | A escolha da fonte vira dependência própria (`get_fonte_busca`), sobrescrevível nos testes |
| Divergência de URL `db.py` × `alembic.ini` (usuários) | `db.py:5`, `alembic.ini:89` | Confusão ao criar o 2º alembic | O alembic das sessões tem `.ini` e diretório próprios; a dívida dos usuários segue registrada, sem mexer |
| `tests/test_api.py` com 7 falhas 401 pré-existentes | `tests/test_api.py` | Ruído no gate | Gate continua "verde exceto as 7"; testes novos sobrescrevem `verificar_token_acesso`/`verificar_admin` |
| Testes do repositório precisam de PostgreSQL real (GiST, trava, colunas geradas) | — | Não dá para simular em SQLite | Marcador `postgres`; pulam sem `PLOG_TEST_SESSOES_DATABASE_URL`; roda com `docker run postgres:16` local; a lógica de pareamento e de janela é pura e testada sem banco |
| Carga inicial longa (centenas de milhares de arquivos) | coletor | Horas de SSH; base incompleta nesse tempo | `PLOG_BUSCA_FONTE=nfdump` até a carga terminar; `--max-arquivos` por execução; progresso no status |
| `OFFSET` alto em resultados grandes | busca | Páginas finais lentas | Aceito (tamanho de página ≤ 1000); se incomodar, paginação por cursor numa feature própria |
| Retenção por `DELETE` diário (~100 mil linhas) | limpeza | Inchaço da tabela | `autovacuum` padrão basta nesse volume; particionar por mês fica como evolução, não agora |
| A fonte antiga (`FlowService` + lookahead/lookbehind) fica duplicada por um tempo | `flow_service.py` | Dois caminhos para manter | Removida numa feature seguinte, depois de 2 semanas com a base em produção sem incidente |

---

## Tech Decisions

| Decisão | Escolha | Por quê |
| ------- | ------- | ------- |
| Acesso ao banco | SQLAlchemy 2 Core + psycopg 3 (sem ORM nas sessões) | Inserção em lote e SQL de intervalo/janela ficam explícitos; SQLAlchemy 2.0.51 já está no lock |
| Tipo dos IPs | `inet` | Valida no banco e entra no índice GiST com `btree_gist` |
| Busca por intervalo | Colunas geradas `tsrange`/`int4range` + GiST composto | `&&`/`@>` usam índice; um B-tree em `(ip_nat, abertura)` varreria todas as sessões anteriores ao fim da janela |
| Trechos da janela | `OR` de `periodo && tsrange(...)`, depois de unir trechos que encostam | Certeza de uso do índice (BitmapOr); dia inteiro em N dias vira um trecho só |
| Agendamento | systemd timer + `oneshot` a cada 2 min | Reinício e logs pelo systemd; a trava impede sobreposição |
| Proveniência | `arquivo_abertura` / `arquivo_fechamento` na sessão | Aponta o `nfcapd` que comprova cada borda, sem guardar o evento cru |
| Carga inicial | O mesmo ciclo do coletor, com `--max-arquivos` | Um caminho só; nada de rotina especial para testar |
