# Arquivos nfcapd e formato do horário — CONFIRMADOS no servidor real (T0)

✅ **Verificado em 2026-12-09, ~12:27 (−03)**, no servidor de flows, entrando pelo servidor do PLog com o mesmo usuário que o PLog usa.

## Ambiente

| Item | Valor |
| ---- | ----- |
| nfdump | `/usr/local/bin/nfdump`, **1.7.8-e198c8b**, `lz4` (mesma versão de julho) |
| Fuso do servidor de flows | `America/Sao_Paulo (-03)` |
| Fuso do servidor do PLog | `America/Sao_Paulo (-03)` |
| Pasta do dia | `/var/flows/rj02bd01/AAAA-MM-DD/` |
| Pastas de hora | **dois dígitos**: `00`, `01`, … `23`; a pasta da hora corrente já existe enquanto é gravada |
| Dono e permissão dos arquivos | `root`, `-r--r--r--` (o usuário `plog` lê) |

## Arquivos

Saída real de `ls -la --time-style=full-iso /var/flows/rj02bd01/2026-12-09/11/` (resumida):

```
43546 2026-12-09 11:05:00.629 -0300 nfcapd.202612091100
56426 2026-12-09 11:10:00.697 -0300 nfcapd.202612091105
...
56846 2026-12-09 11:55:01.201 -0300 nfcapd.202612091150
52366 2026-12-09 12:00:00.437 -0300 nfcapd.202612091155
```

- Nome: **`nfcapd.AAAAMMDDhhmm`**, confirmado.
- Rotação: **5 minutos, 12 arquivos por hora**, cada um na pasta da hora do seu carimbo.
- O arquivo é fechado (última modificação) **no fim do intervalo**: `...1100` termina às 11:05.
- Tamanho: ~45–60 KB por arquivo.
- Nenhum outro arquivo na pasta de uma hora já fechada. O nome do arquivo em gravação não foi
  visto (ele fica na pasta da hora corrente), mas não importa: o coletor só aceita nomes que
  casam exatamente `^nfcapd\.\d{12}$`, e qualquer outro é ignorado.

## Carimbo do nome = INÍCIO do intervalo

`nfdump -r .../11/nfcapd.202612091100 -o json`:

| | `t_event` |
| - | - |
| primeiro evento | `2026-12-09T10:59:59.594` |
| último evento | `2026-12-09T11:04:57.361` |

O arquivo `...1100` cobre **11:00–11:05**. Portanto
`base_atualizada_ate = carimbo do último arquivo processado + 5 min`.

## Formato do evento

Campos reais de um `create` (IPs trocados por endereços de exemplo; o formato é o real):

```json
"type" : "EVENT",
"first" : "2026-12-09T10:59:59.594",
"received" : "2026-12-09T11:00:00.518",
"proto" : 17,
"src4_addr" : "100.64.0.10",
"ip4_router" : "172.16.2.1",
"src4_xlt_ip" : "203.0.113.10",
"nat_event" : "NAT translation create",
"t_event" : "2026-12-09T10:59:59.594",
"pblock_start" : 25600,
"pblock_end" : 0,
"pblock_size" : 512
```

- `t_event`: **ISO sem fuso, com milissegundos**, no horário local (−03), o mesmo referencial
  das pastas. O `timestamp_evento` atual lê sem conversão (não há `t_first`; cai em `t_event`).
  O risco de deslocamento de 3 h está descartado.
- `pblock_end` vem `0`: o fim do bloco é `pblock_start + pblock_size − 1` (`_port_block_limits`).
- A chave da sessão `(ip4_router, src4_addr, src4_xlt_ip, pblock_start, pblock_size)` está
  completa no evento.

## Achado novo: evento anterior ao carimbo

O primeiro evento do `...1100` tem `t_event` **10:59:59.594**, antes do carimbo, e
`received` 11:00:00.518. O arquivo é decidido pela **chegada** ao coletor do nfcapd, não pela
hora do evento. Por isso arquivos vizinhos podem ter horários que se cruzam por cerca de 1 s.

Consequência para o coletor: se o `create` de uma sessão chegar atrasado (arquivo N+1) e o
`delete` chegar no prazo (arquivo N), o `delete` é processado primeiro e vira parcial, e o
`create` depois vira uma sessão aberta **para sempre**. Por isso foi acrescentada a regra da
parcial vizinha (spec, Coletor AC14; design, Pareamento).
