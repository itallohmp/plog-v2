# LESSONS — auto-maintained by scripts/lessons.py

> Machine-owned. Do NOT hand-edit. Changes are overwritten on the next `lessons.py` write.
> Canonical state lives in `.specs/lessons.json`. Edit lessons only via the script.
> promote_threshold=2 distinct features · window_days=45 · quarantine_threshold=2

## Confirmed (load these at Specify/Design)

Corroborated across multiple features. Safe to apply as guidance.

### L-005 — Critério de tela sem harness JS: deixar a lógica de decisão em funções puras testáveis e registrar a conferência manual no navegador por critério
- signal: `ac_gap` · recurrence: 3 feature(s) · scope: `frontend` · harmful: 0
- features: filtro-protocolo, filtro-status, sessoes-nat
- evidence: PROTO-08, PROTO-09 (frontend) (+2 more)
- last seen: 2026-12-09T22:27:26Z

## Candidates (under observation — do NOT load as guidance yet)

Seen once or not yet corroborated. Tracked, not trusted.

### L-001 — Incluir na entrada um item que deve ser filtrado e asserir que ele não aparece, não só que os itens esperados aparecem
- signal: `surviving_mutant` · recurrence: 1 feature(s) · scope: `testes` · harmful: 0
- features: regressao-intervalo-datas
- evidence: validation.md mutantes a-v1/a-v2 (testes)
- last seen: 2026-12-09T22:27:25Z

### L-002 — Quando dois caminhos levantam a mesma exceção, asserir a mensagem com pytest.raises(match=...) para distingui-los
- signal: `spec_precision_gap` · recurrence: 1 feature(s) · scope: `testes` · harmful: 0
- features: regressao-intervalo-datas
- evidence: RINT-04 (mutante b) (testes)
- last seen: 2026-12-09T22:27:25Z

### L-003 — Testar a ligação da rota com um espião no serviço injetado, para que um parâmetro esquecido na chamada quebre um teste
- signal: `surviving_mutant` · recurrence: 1 feature(s) · scope: `rotas` · harmful: 0
- features: filtro-protocolo
- evidence: validation.md MUT-G (routes/flows.py:55) (rotas)
- last seen: 2026-12-09T22:27:25Z

### L-004 — Asserir status HTTP e corpo do erro de validação na rota, não só o ValidationError do schema
- signal: `ac_gap` · recurrence: 1 feature(s) · scope: `rotas` · harmful: 0
- features: filtro-protocolo
- evidence: PROTO-06 (rotas)
- last seen: 2026-12-09T22:27:26Z

### L-006 — Manter a tabela de rastreio da spec com uma linha para cada critério numerado testado
- signal: `spec_precision_gap` · recurrence: 1 feature(s) · scope: `specs` · harmful: 0
- features: filtro-status
- evidence: STAT-08 fora da tabela de rastreio (specs)
- last seen: 2026-12-09T22:27:27Z

### L-007 — Dar a cada edge case da spec um teste próprio, mesmo quando não é critério numerado
- signal: `ac_gap` · recurrence: 1 feature(s) · scope: `testes` · harmful: 0
- features: sessoes-nat
- evidence: Edge case protocolo do par (flow_service.py:23-37) (testes)
- last seen: 2026-12-09T22:27:27Z

## Quarantined (failed when applied — ignore)

A confirmed lesson that recurred alongside failure. Kept for the maintainer to review.

_none_
