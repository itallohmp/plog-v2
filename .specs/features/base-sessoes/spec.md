# Base de Sessões NAT — histórico persistente das traduções

## Problem Statement

Hoje cada busca relê os arquivos `nfcapd` **só dos dias consultados** e tenta completar as
sessões olhando no máximo 3 dias para frente (lookahead) e 3 para trás (lookbehind). Como uma
alocação de bloco dura até 6 meses, a pergunta do ofício — *"quem usava o IP público X, porta Y,
no instante T?"* — falha quando o bloco abriu bem antes da janela e não teve nenhum evento
dentro dela: não há `create` nem `delete` no período, nada dispara a busca para trás, e a
sessão simplesmente não aparece. Também sobram sessões "abertas" que já fecharam e sessões
"parciais" sem abertura.

Esta feature troca a releitura por uma **base contínua**: um coletor lê cada arquivo `nfcapd`
novo, grava a sessão quando a tradução abre (`create`) e grava o fechamento quando ela fecha
(`delete`). A linha **não é apagada** ao fechar: vira histórico por 12 meses. A busca passa a
consultar essa base.

## Goals

- [ ] Responder "quem estava com o IP X, porta Y, no instante T" para **qualquer** instante dos
      últimos 12 meses, inclusive com a sessão aberta meses antes da janela.
- [ ] Eliminar o "aberta, verificado até…" e as sessões parciais causadas pelo limite de 3 dias.
- [ ] Busca de um ofício (IP + porta + 1 dia) em menos de 2 s.
- [ ] Zero regressão nos filtros existentes (datas, horas, IP, porta, protocolo, estado).

## Out of Scope

| Item | Motivo |
| ---- | ------ |
| Busca por instante exato (IP + porta + data/hora → assinante) como modo novo da tela | Decidido manter a mesma tela com a regra nova (context.md). A consulta por instante fica possível na base e vira feature própria se fizer falta. |
| Mover os usuários do SQLite para o PostgreSQL | Usuários seguem no SQLite; só as sessões vão para o PostgreSQL. A divergência de URL `db.py` × `alembic.ini` continua dívida separada. |
| Várias rotas/roteadores de coleta na mesma instância | Hoje há uma rota por instância (`PLOG_FLOW_ROUTE`). O roteador já faz parte da chave, então a base comporta várias no futuro. |
| Guardar os eventos crus (todos os `create`/`delete`) | A base guarda sessões, com o evento de abertura e o de fechamento. Os arquivos `nfcapd` continuam no servidor de flows como fonte original. |
| Exportação/relatório formal para ofício (PDF etc.) | Outra frente. |
| Tela de acompanhamento do coletor | O estado sai no endpoint de status e nos logs; uma tela fica para depois. |

---

## Assumptions & Open Questions

| Assumption / decisão | Chosen default | Rationale | Confirmed? |
| -------------------- | -------------- | --------- | ---------- |
| Banco das sessões | PostgreSQL, URL em `PLOG_SESSOES_DATABASE_URL` | ~100 mil sessões/dia (~36 milhões em 12 meses), coletor e API lendo e gravando ao mesmo tempo | y |
| Onde roda o coletor | No servidor do PLog, pelo mesmo SSH + nfdump do `FlowRepository` | Nada instalado no servidor de flows; um lugar só | y |
| Carga inicial | Todos os arquivos que existirem no servidor de flows, do mais antigo ao mais novo | O banco já nasce sabendo quem está aberto desde lá atrás | y |
| Tela | Mesmos filtros; entram as sessões **ativas em algum momento da janela** | Responde o ofício sem mudar o uso da tela | y |
| Histórico | Sessões fechadas ficam 12 meses (`PLOG_RETENCAO_MESES=12`); abertas nunca são apagadas | Marco Civil, art. 13: registros de conexão por 1 ano | y |
| Carga inicial = coletor normal | Não há rotina separada: o coletor processa **todo arquivo ainda não processado**, em ordem cronológica. Com o banco vazio, isso já é a carga inicial | Um caminho só, testado uma vez | y |
| Unidade de processamento | O arquivo `nfcapd` fechado (`nfcapd.AAAAMMDDhhmm`, 5 min, carimbo = início do intervalo); qualquer outro nome é ignorado | **Confirmado na T0** (`nfcapd-arquivos.md`) | y |
| Ordem dos arquivos | Do mais antigo ao mais novo, pelo carimbo do nome; um arquivo só é processado depois de todos os anteriores | O pareamento LIFO depende da ordem real dos eventos | y |
| Arquivo que falha sempre (corrompido) | Após 3 tentativas em ciclos diferentes, fica marcado `falhou` com o erro e o coletor segue para o próximo | Um arquivo podre não pode parar a base para sempre; a falha fica visível no status | y |
| Evento sem chave, sem horário legível ou não classificável | Grava sessão `indefinida` (sem chave), como a tela faz hoje | Nada some; volume desprezível (em produção todo evento tem `nat_event`) | y |
| Horário gravado | Como o nfdump entrega (sem fuso, horário do servidor de flows), mesma convenção do parser atual (`timestamp_evento`) | **Confirmado na T0**: `t_event` ISO sem fuso, servidores em `America/Sao_Paulo`, mesmo referencial das pastas | y |
| Folga entre arquivos vizinhos | `PLOG_COLETOR_FOLGA_S = 60` | T0 mostrou eventos ~1 s antes do carimbo do arquivo (o arquivo segue a chegada, não o horário do evento); 60 s cobre atrasos maiores sem risco de juntar sessões de verdade (um bloco não é desalocado e realocado em menos de 1 min) | n |
| Janela com faixa de horas | Para cada dia do intervalo, as horas selecionadas daquele dia, como hoje (22→2 = 22h–24h e 0h–3h do **mesmo** dia) | Mantém exatamente o que a busca atual lê | y |
| IP na busca | Casa com origem, IP NAT ou roteador | Eventos de bloco CGNAT não têm destino; hoje o filtro também casa esses três campos | y |
| Porta na busca | Casa quando `bloco_inicio ≤ porta ≤ bloco_fim` | Eventos de bloco não trazem porta avulsa; a checagem por bloco é a que importa | y |
| Fonte da busca durante a implantação | `PLOG_BUSCA_FONTE=base` (padrão) ou `nfdump` (caminho antigo, com lookahead/lookbehind) | Permite voltar atrás enquanto a carga inicial roda; o caminho antigo sai numa versão seguinte | y |
| Usuário do banco | Um usuário só para o PLog, com permissão apenas nas tabelas de sessões; senha só no ambiente | A base guarda IP de assinante: dado pessoal | y |
| Resumo e anomalias | Mesmas definições de hoje (contagem por estado, duração média, pico de concorrência por IP de origem), calculadas sobre as sessões da janela | Sem mudança de significado; como calcular (SQL ou memória) fica para o Design | y |

**Open questions:** none — as quatro decisões de desenho foram respondidas (context.md) e o
restante está registrado acima como padrão escolhido, confirmado pelo usuário em 2026-12-09.

---

## User Stories

### P1: Coletor grava e fecha sessões a partir dos arquivos nfcapd ⭐ MVP

**User Story**: Como analista do NOC, quero que cada tradução NAT seja gravada ao abrir e
fechada ao terminar, para que a base saiba quem está com cada bloco em qualquer momento, sem
depender da janela que estou consultando.

**Why P1**: Sem a base alimentada nada mais funciona; é o coração da feature.

**Acceptance Criteria**:

1. WHEN existe um arquivo `nfcapd` rotacionado ainda não processado THEN o coletor SHALL lê-lo com o nfdump e aplicar seus eventos ao banco em ordem cronológica real (horário parseado; empate pela ordem no arquivo).
2. WHEN o evento é `create` com chave completa `(roteador, origem, ip_nat, bloco_inicio, bloco_tamanho)` THEN o coletor SHALL inserir uma sessão com `abertura` = horário do evento e `fechamento` vazio (estado `aberta`).
3. WHEN o evento é `delete` e existe sessão aberta da mesma chave com `abertura ≤` horário do delete THEN o coletor SHALL fechar **a de abertura mais recente** (LIFO), gravando `fechamento` = horário do delete.
4. WHEN o evento é `delete` e não existe sessão aberta casável da mesma chave THEN o coletor SHALL inserir uma sessão fechada com `abertura` vazia e `parcial = verdadeiro`.
5. WHEN a mesma chave é realocada (create A, delete A, create B, delete B) THEN a base SHALL ter DUAS sessões, sem o delete de B fechar a sessão de A.
6. WHEN o evento não é classificável, não tem chave completa ou tem horário ilegível THEN o coletor SHALL gravar uma sessão `indefinida` com o horário (se legível) e os campos disponíveis.
7. WHEN o arquivo termina de ser aplicado THEN o coletor SHALL registrá-lo como processado (caminho, carimbo do nome, quantidade de creates, deletes, parciais e indefinidos) **na mesma transação** das sessões que ele gerou.
8. WHEN um arquivo já registrado como processado é encontrado de novo THEN o coletor SHALL ignorá-lo, sem alterar nenhuma sessão.
9. WHEN a leitura ou a gravação de um arquivo falha no meio THEN o coletor SHALL desfazer tudo o que aquele arquivo gravou, não registrá-lo como processado e não processar arquivos posteriores nesse ciclo.
10. WHEN o mesmo arquivo falha em 3 ciclos diferentes THEN o coletor SHALL registrá-lo como `falhou` (com a mensagem de erro) e seguir para o próximo arquivo no ciclo seguinte.
11. WHEN o arquivo é o de gravação corrente (`nfcapd.current.*`) THEN o coletor SHALL ignorá-lo.
12. WHEN um segundo coletor é iniciado enquanto outro está rodando THEN o segundo SHALL encerrar sem processar nada (trava exclusiva no banco).
13. WHEN o banco está vazio THEN o coletor SHALL processar todos os arquivos existentes no servidor de flows, do mais antigo ao mais novo (carga inicial), pelo mesmo caminho dos itens 1–10.
14. WHEN chega um `create` e já existe uma sessão parcial da mesma chave com `fechamento` entre o horário do create e esse horário + `PLOG_COLETOR_FOLGA_S`, sem nenhuma outra sessão da chave aberta nesse intervalo, THEN o coletor SHALL completar essa parcial com a abertura do create (vira fechada, `parcial = falso`) em vez de criar uma sessão aberta.

**Independent Test**: com arquivos nfcapd de exemplo (modo local) e um PostgreSQL de teste,
rodar o coletor duas vezes: na primeira o par create/delete vira 1 sessão fechada com a
duração certa; na segunda nada muda.

---

### P1: Busca consulta a base ⭐ MVP

**User Story**: Como analista, quero que a busca mostre toda sessão que estava ativa no
período pesquisado, inclusive as abertas meses antes, para responder o ofício sem ambiguidade.

**Why P1**: É o que resolve o erro relatado; sem isso a base não muda nada para o usuário.

**Acceptance Criteria**:

1. WHEN a busca é feita com `PLOG_BUSCA_FONTE=base` THEN o sistema SHALL ler as sessões do banco, sem nenhuma chamada SSH/nfdump.
2. WHEN a janela é `[início, fim]` (dias × faixa de horas) THEN o sistema SHALL retornar toda sessão com `(abertura vazia ou abertura < fim)` **e** `(fechamento vazio ou fechamento ≥ início)` em pelo menos um trecho da janela.
3. WHEN a sessão abriu antes da janela e fechou dentro dela, depois dela, ou continua aberta THEN ela SHALL aparecer com a `abertura` e o `fechamento` reais (nunca parcial por causa da janela).
4. WHEN o filtro de IP é informado THEN o sistema SHALL retornar só sessões em que a origem, o IP NAT ou o roteador seja igual ao IP.
5. WHEN o filtro de porta é informado THEN o sistema SHALL retornar só sessões com `bloco_inicio ≤ porta ≤ bloco_fim` (`bloco_fim = bloco_inicio + bloco_tamanho − 1`).
6. WHEN os filtros de protocolo e de estado são informados THEN o sistema SHALL aplicá-los com o mesmo significado de hoje e compor todos os filtros por E.
7. WHEN a sessão está aberta THEN o estado SHALL ser `aberta` e a resposta SHALL trazer `base_atualizada_ate` = carimbo do último arquivo processado, no lugar de `verificado_ate`.
8. WHEN a janela termina depois de `base_atualizada_ate` THEN a resposta SHALL trazer o aviso de que o período posterior ainda não foi processado.
9. WHEN a janela inteira é anterior ao arquivo mais antigo processado ou posterior a `base_atualizada_ate` THEN a API SHALL responder 404 ("sem dados processados para o período"), mantendo o contrato atual.
10. WHEN a janela está coberta pela base mas nenhuma sessão casa os filtros THEN a API SHALL responder 200 com lista vazia.
11. WHEN há resultados THEN o sistema SHALL ordená-los pelo início conhecido (`abertura`, ou `fechamento` nas parciais), do mais antigo ao mais novo, e paginar no banco; `total` = número de sessões que casam.
12. WHEN a busca retorna THEN `resumo` e `anomalias` SHALL ter os mesmos campos e o mesmo significado de hoje, calculados sobre todas as sessões que casam (não só a página).
13. WHEN `PLOG_BUSCA_FONTE=nfdump` THEN a busca SHALL funcionar exatamente como hoje (caminho antigo intacto).

**Independent Test**: base de teste com uma sessão aberta em 10/10 e fechada em 20/11;
busca pelo IP NAT e uma porta do bloco em 15/11 retorna essa sessão, com abertura 10/10 e
fechamento 20/11.

---

### P2: Retenção de 12 meses

**User Story**: Como responsável pelo PLog, quero que a base guarde as sessões fechadas por 12
meses e descarte as mais antigas, para cumprir a guarda legal sem crescer para sempre.

**Why P2**: A base funciona sem a limpeza nos primeiros meses; ela precisa existir antes de
completar um ano.

**Acceptance Criteria**:

1. WHEN a limpeza roda THEN o sistema SHALL apagar as sessões com `fechamento` anterior a agora − `PLOG_RETENCAO_MESES` meses (padrão 12).
2. WHEN a sessão está aberta (`fechamento` vazio) THEN a limpeza SHALL nunca apagá-la, qualquer que seja a idade.
3. WHEN a limpeza termina THEN o sistema SHALL registrar em log quantas sessões apagou e até que data.
4. WHEN `PLOG_RETENCAO_MESES` é menor que 12 THEN o sistema SHALL recusar subir, com mensagem explicando o mínimo legal.

**Independent Test**: base com sessões fechadas há 13 e há 11 meses e uma aberta há 14: após a
limpeza só restam a de 11 meses e a aberta.

---

### P2: Estado do coletor visível

**User Story**: Como administrador, quero ver até onde a base foi atualizada e se algum arquivo
falhou, para saber se a resposta de um ofício está completa.

**Why P2**: Sem isso uma base atrasada responde "sem sessão" sem ninguém perceber — o pior
erro para um sistema que responde ofício.

**Acceptance Criteria**:

1. WHEN um administrador chama `GET /api/coletor/status` THEN a API SHALL retornar: arquivo mais antigo e mais recente processados, atraso em minutos em relação a agora, arquivos pendentes, arquivos `falhou` (com erro) e se a carga inicial terminou.
2. WHEN quem chama não é administrador THEN a API SHALL responder 403; sem token, 401.
3. WHEN o coletor processa um arquivo THEN SHALL registrar em log: arquivo, eventos lidos, creates, deletes, parciais, indefinidos e duração.
4. WHEN o atraso passa de 30 minutos THEN o status SHALL marcar `atrasado = verdadeiro`.

**Independent Test**: com um arquivo `falhou` e o último processado há 40 minutos, o status
mostra o arquivo com o erro e `atrasado = verdadeiro`.

---

### P3: Aviso de base atrasada na tela

**User Story**: Como analista, quero ver na tela até quando a base está atualizada, para não
tomar "nenhuma sessão" como resposta definitiva quando o período ainda não foi processado.

**Acceptance Criteria**:

1. WHEN a busca retorna THEN a tela SHALL mostrar "Base atualizada até <data e hora>".
2. WHEN a resposta traz o aviso de período não processado THEN a tela SHALL mostrá-lo junto do resultado, em texto (não só cor).
3. WHEN a sessão está aberta THEN o selo `aberta` SHALL mostrar "aberta até <base_atualizada_ate>" no lugar de "verificado até".

---

## Edge Cases

- WHEN duas sessões da mesma chave estão abertas ao mesmo tempo (anomalia) THEN o delete SHALL fechar a de abertura mais recente (LIFO), como hoje.
- WHEN o delete tem horário anterior à abertura de todas as sessões abertas da chave THEN SHALL virar sessão parcial, sem fechar nenhuma delas.
- WHEN um arquivo não tem nenhum evento (`No matching flows`) THEN o coletor SHALL registrá-lo como processado com zero eventos.
- WHEN a pasta de um dia não existe ou está vazia THEN o coletor SHALL seguir para o próximo dia sem erro.
- WHEN o create vem com protocolo 0/ausente e o delete com protocolo válido THEN a sessão SHALL ficar com o protocolo válido (regra atual de `_protocolo_da_sessao`).
- WHEN o servidor de flows está fora (SSH falha) THEN o coletor SHALL encerrar o ciclo sem gravar nada e tentar no próximo, sem marcar o arquivo como `falhou` por queda de conexão.
- WHEN o PostgreSQL está fora THEN a busca SHALL responder 503 com mensagem clara, nunca uma lista vazia.
- WHEN a busca cobre 366 dias sem filtro de IP nem de porta THEN o sistema SHALL responder sem carregar a base inteira na memória (paginação e agregações no banco).

---

## Requirement Traceability

| Requirement ID | Story | Tasks | Status |
| -------------- | ----- | ----- | ------ |
| BASE-01 | P1 Coletor AC1, AC11 (lê arquivos rotacionados em ordem) | T0, T7, T9 | In Tasks |
| BASE-02 | P1 Coletor AC2 (create → aberta) | T3, T4, T9 | In Tasks |
| BASE-03 | P1 Coletor AC3, AC5 (delete fecha LIFO; realocação) | T3, T4, T9 | In Tasks |
| BASE-04 | P1 Coletor AC4, AC14 (delete órfão → parcial; parcial vizinha completada) | T4, T8, T9 | In Tasks |
| BASE-05 | P1 Coletor AC6 (indefinida preservada) | T4, T9 | In Tasks |
| BASE-06 | P1 Coletor AC7, AC8 (registro transacional; idempotência) | T2, T8, T9 | In Tasks |
| BASE-07 | P1 Coletor AC9, AC10 (falha desfaz; `falhou` após 3) | T8, T9 | In Tasks |
| BASE-08 | P1 Coletor AC12 (um coletor por vez) | T8, T9 | In Tasks |
| BASE-09 | P1 Coletor AC13 (carga inicial pelo mesmo caminho) | T9, T16 | In Tasks |
| BASE-10 | P1 Busca AC1–AC3 (sobreposição com a janela, datas reais) | T2, T5, T10, T12, T13 | In Tasks |
| BASE-11 | P1 Busca AC4–AC6 (IP, porta no bloco, protocolo, estado) | T10 | In Tasks |
| BASE-12 | P1 Busca AC7–AC10 (`base_atualizada_ate`, aviso, 404/200) | T0, T12, T13 | In Tasks |
| BASE-13 | P1 Busca AC11–AC12 (ordem, paginação, resumo, anomalias) | T6, T10, T11, T12 | In Tasks |
| BASE-14 | P1 Busca AC13 (fonte `nfdump` intacta) | T1, T13 | In Tasks |
| BASE-15 | P2 Retenção AC1–AC4 | T1, T14, T16 | In Tasks |
| BASE-16 | P2 Status AC1–AC4 | T15, T16 | In Tasks |
| BASE-17 | P3 Aviso na tela AC1–AC3 | T17 | In Tasks |

**Coverage:** 17 requisitos, 17 mapeados para tarefas, 0 sem tarefa.

---

## Implicit-Requirement Dimensions

| Dimensão | Cobertura |
| -------- | --------- |
| Validação de entrada e limites | Busca: mesmos validadores do `FlowQuery` (IP, porta 0–65535, 366 dias). Coletor: só IPs válidos e inteiros entram na chave; resto vira `indefinida` (BASE-05). |
| Falha / falha parcial | Transação por arquivo, desfaz no erro (BASE-07); SSH fora não marca `falhou`; banco fora → 503 na busca. |
| Idempotência / repetição | Registro do arquivo na mesma transação; arquivo repetido ignorado (BASE-06). |
| Autorização | Busca exige o JWT atual; status do coletor só para admin (BASE-16); usuário do banco com permissão mínima. |
| Concorrência / ordem | Arquivos em ordem cronológica; trava exclusiva de coletor (BASE-08); a API só lê. |
| Ciclo de vida dos dados | Retenção de 12 meses das fechadas; abertas nunca apagadas (BASE-15). |
| Observabilidade | Log por arquivo e endpoint de status com atraso e falhas (BASE-16). |
| Falha de dependência externa | Servidor de flows fora: tenta no próximo ciclo; PostgreSQL fora: 503. |
| Integridade das transições | Só `aberta → fechada` (via delete casado); `fechada` nunca reabre; parcial nasce fechada. |

---

## Success Criteria

- [ ] Um bloco aberto há mais de 30 dias e ainda alocado aparece na busca de qualquer dia desse período, com a abertura real.
- [ ] Busca de ofício (IP NAT + porta + 1 dia) responde em menos de 2 s com a base de 12 meses.
- [ ] Rodar o coletor duas vezes sobre os mesmos arquivos não altera nenhuma sessão.
- [ ] Realocação de bloco nunca atribui a sessão ao assinante errado (teste + sensor de mutação, como na feature `sessoes-nat`).
- [ ] Carga inicial termina sem arquivo `falhou` não explicado, e o atraso normal fica abaixo de 10 minutos.
