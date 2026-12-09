"""Pareamento LIFO do coletor (feature base-sessoes, T4; spec Coletor AC1-AC6, AC14)."""

from datetime import datetime, timedelta

from app.coletor.pareamento import (
    Completar,
    Fechamento,
    SessaoAberta,
    SessaoParcial,
    planejar,
)

ROTEADOR, ORIGEM, NAT = "172.16.2.1", "100.64.0.10", "203.0.113.10"
CHAVE = (ROTEADOR, ORIGEM, NAT, 25600, 512)
OUTRA = (ROTEADOR, "100.64.0.11", NAT, 26112, 512)


def _t(h, m=0, s=0, ms=0):
    return datetime(2026, 12, 9, h, m, s, ms * 1000)


def _ev(classe, ts, *, origem=ORIGEM, nat=NAT, roteador=ROTEADOR, pblock=25600, size=512, proto=6, **extra):
    evento = {
        "type": "EVENT",
        "nat_event": {"create": "NAT translation create", "delete": "NAT translation delete"}.get(classe, classe),
        "t_event": ts.isoformat() if isinstance(ts, datetime) else ts,
        "src4_addr": origem,
        "src4_xlt_ip": nat,
        "ip4_router": roteador,
        "pblock_start": pblock,
        "pblock_size": size,
        "pblock_end": 0,
        "proto": proto,
    }
    evento.update(extra)
    return {k: v for k, v in evento.items() if v is not None}


class TestAberturaEFechamento:
    def test_create_vira_sessao_aberta(self):
        plano = planejar([_ev("create", _t(10))])

        assert plano.fechamentos == [] and plano.completar == []
        (nova,) = plano.novas
        assert (nova.status, nova.abertura, nova.fechamento, nova.parcial) == ("aberta", _t(10), None, False)
        assert (nova.roteador, nova.origem, nova.ip_nat) == (ROTEADOR, ORIGEM, NAT)
        assert (nova.bloco_inicio, nova.bloco_tamanho, nova.bloco_fim) == (25600, 512, 26111)
        assert nova.protocolo == "TCP"
        assert nova.chave == CHAVE

    def test_create_e_delete_no_mesmo_arquivo_vira_fechada(self):
        plano = planejar([_ev("create", _t(10)), _ev("delete", _t(10, 5, 30))])

        (nova,) = plano.novas
        assert (nova.status, nova.abertura, nova.fechamento, nova.parcial) == ("fechada", _t(10), _t(10, 5, 30), False)
        assert (nova.fechamento - nova.abertura).total_seconds() == 330
        assert plano.fechamentos == []

    def test_delete_fecha_a_aberta_do_banco(self):
        abertas = {CHAVE: [SessaoAberta(id=41, abertura=_t(8), protocolo="TCP")]}

        plano = planejar([_ev("delete", _t(10))], abertas)

        assert plano.fechamentos == [Fechamento(id=41, fechamento=_t(10), protocolo="TCP")]
        assert plano.novas == []

    def test_delete_de_outra_chave_nao_fecha(self):
        abertas = {OUTRA: [SessaoAberta(id=41, abertura=_t(8), protocolo="TCP")]}

        plano = planejar([_ev("delete", _t(10))], abertas)

        assert plano.fechamentos == []
        assert [n.parcial for n in plano.novas] == [True]


class TestLifo:
    def test_fecha_a_de_abertura_mais_recente_entre_banco_e_arquivo(self):
        abertas = {CHAVE: [SessaoAberta(id=41, abertura=_t(8), protocolo="TCP")]}
        eventos = [_ev("create", _t(9)), _ev("delete", _t(10)), _ev("delete", _t(11))]

        plano = planejar(eventos, abertas)

        # O delete das 10:00 fecha a do arquivo (09:00, mais recente); o das 11:00, a do banco.
        (nova,) = plano.novas
        assert (nova.abertura, nova.fechamento) == (_t(9), _t(10))
        assert plano.fechamentos == [Fechamento(id=41, fechamento=_t(11), protocolo="TCP")]

    def test_entre_duas_do_banco_fecha_a_mais_recente(self):
        abertas = {
            CHAVE: [
                SessaoAberta(id=2, abertura=_t(9), protocolo="TCP"),
                SessaoAberta(id=1, abertura=_t(8), protocolo="TCP"),
            ]
        }

        plano = planejar([_ev("delete", _t(10))], abertas)

        assert [f.id for f in plano.fechamentos] == [2]

    def test_aberta_posterior_ao_delete_nao_e_candidata(self):
        abertas = {CHAVE: [SessaoAberta(id=1, abertura=_t(8), protocolo="TCP"), SessaoAberta(id=2, abertura=_t(11), protocolo="TCP")]}

        plano = planejar([_ev("delete", _t(10))], abertas)

        assert [f.id for f in plano.fechamentos] == [1]

    def test_abertura_igual_ao_delete_e_candidata(self):
        abertas = {CHAVE: [SessaoAberta(id=1, abertura=_t(10), protocolo="TCP")]}

        plano = planejar([_ev("delete", _t(10))], abertas)

        assert [f.id for f in plano.fechamentos] == [1]

    def test_realocacao_do_mesmo_bloco_gera_duas_sessoes(self):
        eventos = [
            _ev("create", _t(10)),
            _ev("delete", _t(10, 5)),
            _ev("create", _t(10, 10)),
            _ev("delete", _t(10, 15)),
        ]

        plano = planejar(eventos)

        assert [(n.status, n.abertura, n.fechamento) for n in plano.novas] == [
            ("fechada", _t(10), _t(10, 5)),
            ("fechada", _t(10, 10), _t(10, 15)),
        ]


class TestParcial:
    def test_delete_sem_aberta_vira_parcial(self):
        plano = planejar([_ev("delete", _t(10))])

        (nova,) = plano.novas
        assert (nova.status, nova.abertura, nova.fechamento, nova.parcial) == ("fechada", None, _t(10), True)
        assert nova.chave == CHAVE

    def test_delete_anterior_a_todas_as_aberturas_vira_parcial(self):
        abertas = {CHAVE: [SessaoAberta(id=1, abertura=_t(10), protocolo="TCP")]}

        plano = planejar([_ev("delete", _t(9))], abertas)

        assert plano.fechamentos == []
        assert [(n.fechamento, n.parcial) for n in plano.novas] == [(_t(9), True)]


class TestParcialVizinha:
    """Caso real da T0: delete as 10:59:59.8 lido no arquivo ...1055, create as
    10:59:59.5 lido no ...1100 (o arquivo segue a chegada, nao o horario)."""

    def test_create_completa_a_parcial_do_banco(self):
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(10, 59, 59, 800), protocolo="TCP")]}

        plano = planejar([_ev("create", _t(10, 59, 59, 500))], parciais=parciais)

        assert plano.completar == [Completar(id=7, abertura=_t(10, 59, 59, 500), protocolo="TCP")]
        assert plano.novas == []

    def test_parcial_no_limite_da_folga_e_completada(self):
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(11, 0, 59, 500), protocolo="TCP")]}

        plano = planejar([_ev("create", _t(10, 59, 59, 500))], parciais=parciais, folga=timedelta(seconds=60))

        assert [c.id for c in plano.completar] == [7]

    def test_parcial_fora_da_folga_nao_e_completada(self):
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(11, 0, 59, 501), protocolo="TCP")]}

        plano = planejar([_ev("create", _t(10, 59, 59, 500))], parciais=parciais, folga=timedelta(seconds=60))

        assert plano.completar == []
        assert [n.status for n in plano.novas] == ["aberta"]

    def test_parcial_anterior_ao_create_nao_e_completada(self):
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(10, 59, 59, 400), protocolo="TCP")]}

        plano = planejar([_ev("create", _t(10, 59, 59, 500))], parciais=parciais)

        assert plano.completar == []
        assert [n.status for n in plano.novas] == ["aberta"]

    def test_com_outra_aberta_da_chave_nao_completa(self):
        # O delete pode ser da aberta antiga: na duvida, nao junta.
        abertas = {CHAVE: [SessaoAberta(id=1, abertura=_t(9), protocolo="TCP")]}
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(10, 59, 59, 800), protocolo="TCP")]}

        plano = planejar([_ev("create", _t(10, 59, 59, 500))], abertas, parciais)

        assert plano.completar == []
        assert [n.status for n in plano.novas] == ["aberta"]

    def test_completa_a_parcial_mais_proxima(self):
        parciais = {
            CHAVE: [
                SessaoParcial(id=8, fechamento=_t(11, 0, 30), protocolo="TCP"),
                SessaoParcial(id=7, fechamento=_t(11, 0, 0), protocolo="TCP"),
            ]
        }

        plano = planejar([_ev("create", _t(10, 59, 59))], parciais=parciais)

        assert [c.id for c in plano.completar] == [7]

    def test_parcial_completada_nao_e_reaproveitada(self):
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(11, 0, 0), protocolo="TCP")]}
        eventos = [_ev("create", _t(10, 59, 59)), _ev("create", _t(10, 59, 59, 500))]

        plano = planejar(eventos, parciais=parciais)

        assert [c.id for c in plano.completar] == [7]
        assert [n.status for n in plano.novas] == ["aberta"]

    def test_parcial_de_outra_chave_nao_e_completada(self):
        parciais = {OUTRA: [SessaoParcial(id=7, fechamento=_t(11, 0, 0), protocolo="TCP")]}

        plano = planejar([_ev("create", _t(10, 59, 59))], parciais=parciais)

        assert plano.completar == []


class TestIndefinida:
    def test_evento_nao_classificavel_vira_indefinida(self):
        plano = planejar([_ev("EVENT", _t(10))])

        (nova,) = plano.novas
        # AD-008: indefinida e um instante, fechamento = abertura.
        assert (nova.status, nova.abertura, nova.fechamento) == ("indefinida", _t(10), _t(10))
        assert (nova.origem, nova.ip_nat, nova.bloco_inicio) == (ORIGEM, NAT, 25600)
        assert nova.chave is None

    def test_create_sem_ip_nat_vira_indefinida(self):
        plano = planejar([_ev("create", _t(10), nat=None)])

        assert [(n.status, n.origem, n.ip_nat) for n in plano.novas] == [("indefinida", ORIGEM, None)]

    def test_ip_invalido_vira_indefinida_sem_o_ip(self):
        # Nada de texto arbitrario numa coluna inet (e nada de chave com ele).
        plano = planejar([_ev("create", _t(10), origem="1.2.3.4; rm -rf /")])

        assert [(n.status, n.origem, n.ip_nat) for n in plano.novas] == [("indefinida", None, NAT)]

    def test_roteador_invalido_vira_indefinida(self):
        plano = planejar([_ev("delete", _t(10), roteador="nao-ip")])

        assert [(n.status, n.roteador) for n in plano.novas] == [("indefinida", None)]

    def test_horario_ilegivel_vira_indefinida_sem_horario(self):
        plano = planejar([_ev("create", "ontem de tarde")])

        assert [(n.status, n.abertura, n.fechamento) for n in plano.novas] == [("indefinida", None, None)]

    def test_ip_e_normalizado_como_no_banco(self):
        plano = planejar([_ev("create", _t(10), nat="2001:DB8:0:0::1")])

        assert plano.novas[0].ip_nat == "2001:db8::1"


class TestOrdemEProtocolo:
    def test_eventos_fora_de_ordem_sao_pareados_pela_ordem_real(self):
        eventos = [_ev("delete", _t(10, 5)), _ev("create", _t(10))]

        plano = planejar(eventos)

        assert [(n.status, n.abertura, n.fechamento, n.parcial) for n in plano.novas] == [
            ("fechada", _t(10), _t(10, 5), False)
        ]

    def test_empate_de_horario_segue_a_ordem_do_arquivo(self):
        eventos = [_ev("create", _t(10)), _ev("delete", _t(10))]

        plano = planejar(eventos)

        assert [(n.status, n.parcial) for n in plano.novas] == [("fechada", False)]

    def test_protocolo_zero_no_create_usa_o_do_delete(self):
        plano = planejar([_ev("create", _t(10), proto=0), _ev("delete", _t(10, 5), proto=17)])

        assert [n.protocolo for n in plano.novas] == ["UDP"]

    def test_protocolo_zero_no_banco_usa_o_do_delete(self):
        abertas = {CHAVE: [SessaoAberta(id=41, abertura=_t(8), protocolo="0")]}

        plano = planejar([_ev("delete", _t(10), proto=17)], abertas)

        assert plano.fechamentos == [Fechamento(id=41, fechamento=_t(10), protocolo="UDP")]

    def test_parcial_vizinha_com_protocolo_zero_usa_o_nomeado(self):
        parciais = {CHAVE: [SessaoParcial(id=7, fechamento=_t(11), protocolo="UDP")]}

        plano = planejar([_ev("create", _t(10, 59, 59), proto=0)], parciais=parciais)

        assert plano.completar == [Completar(id=7, abertura=_t(10, 59, 59), protocolo="UDP")]


class TestContagem:
    def test_contagem_do_arquivo(self):
        abertas = {CHAVE: [SessaoAberta(id=41, abertura=_t(8), protocolo="TCP")]}
        eventos = [
            _ev("create", _t(10)),  # aberta nova
            _ev("delete", _t(10, 1)),  # fecha a nova
            _ev("delete", _t(10, 2)),  # fecha a do banco
            _ev("delete", _t(10, 3)),  # parcial
            _ev("delete", _t(10, 4), pblock=30000),  # parcial de outra chave
            _ev("EVENT", _t(10, 5)),  # indefinida
            _ev("create", "sem hora"),  # indefinida
        ]

        contagem = planejar(eventos, abertas).contagem

        assert (contagem.eventos, contagem.creates, contagem.deletes, contagem.parciais, contagem.indefinidos) == (7, 1, 4, 2, 2)
