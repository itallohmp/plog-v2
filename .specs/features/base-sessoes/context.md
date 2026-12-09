# Base de Sessões NAT — Context

**Gathered:** 2026-12-09
**Spec:** `.specs/features/base-sessoes/spec.md`
**Status:** Pronto para o Design (depois da revisão da spec)

---

## Origem do pedido

A checagem "este IP/porta estava neste bloco?" falha quando a conexão abriu bem antes da
janela consultada e nunca fechou dentro dela. A ideia do time: um banco onde cada conexão
entra ao abrir e sai ao fechar. Ajuste combinado: **ela não sai ao fechar** — recebe o horário
de fechamento e vira histórico, para que ofícios sobre momentos passados também sejam
respondidos pelo banco.

## Decisões travadas

| Área | Decisão | Por quê |
| ---- | ------- | ------- |
| Histórico | Guardar as sessões fechadas por 12 meses | Ofício pode perguntar sobre um momento passado; Marco Civil, art. 13 |
| Banco | PostgreSQL | ~36 milhões de linhas/ano; coletor gravando enquanto a API lê |
| Coletor | Roda no servidor do PLog, pelo SSH + nfdump já existente | Nada instalado no servidor de flows |
| Carga inicial | Todos os arquivos que existirem no servidor de flows | A base já nasce sabendo o que está aberto desde lá atrás |
| Tela | Mesma tela e filtros; entram as sessões ativas em algum momento da janela | Resolve o ofício sem mudar o uso |

## Livre para o Design

- Como montar a tabela e os índices (sobreposição de intervalo por IP NAT/origem/porta).
- Se o nfdump roda por arquivo ou por pasta de hora na carga inicial (desde que a unidade de idempotência continue sendo o arquivo).
- Como o coletor é agendado (timer do systemd, laço contínuo).
- Migrações do banco das sessões (alembic separado ou o mesmo, com outra URL).
- Resumo e anomalias em SQL ou em memória.

## Ideias adiadas

- Modo de busca por instante exato (IP + porta + data/hora → assinante).
- Tela de acompanhamento do coletor.
- Várias rotas de coleta na mesma instância.
