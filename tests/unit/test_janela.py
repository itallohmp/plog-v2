"""Trechos de tempo consultados pela busca na base (feature base-sessoes, T5)."""

from datetime import date, datetime

from app.schemas.flow import FlowQuery
from app.services.janela import trechos


def _q(**campos):
    return FlowQuery(data=date(2026, 12, 9), **campos)


def _t(dia, hora=0):
    return datetime(2026, 12, dia, hora) if hora < 24 else datetime(2026, 12, dia + 1, 0)


class TestTrechos:
    def test_um_dia_sem_horas(self):
        assert trechos(_q()) == [(_t(9), _t(10))]

    def test_varios_dias_sem_horas_viram_um_trecho(self):
        assert trechos(_q(data_fim=date(2026, 12, 11))) == [(_t(9), _t(12))]

    def test_faixa_de_horas_em_dois_dias(self):
        # 14 a 16 inclui a hora 16 inteira: termina as 17:00.
        assert trechos(_q(data_fim=date(2026, 12, 10), hora_de=14, hora_ate=16)) == [
            (_t(9, 14), _t(9, 17)),
            (_t(10, 14), _t(10, 17)),
        ]

    def test_faixa_que_vira_a_meia_noite_em_um_dia(self):
        assert trechos(_q(hora_de=22, hora_ate=2)) == [
            (_t(9, 0), _t(9, 3)),
            (_t(9, 22), _t(10, 0)),
        ]

    def test_faixa_que_vira_a_meia_noite_une_dias_seguidos(self):
        assert trechos(_q(data_fim=date(2026, 12, 10), hora_de=22, hora_ate=2)) == [
            (_t(9, 0), _t(9, 3)),
            (_t(9, 22), _t(10, 3)),
            (_t(10, 22), _t(11, 0)),
        ]

    def test_uma_hora_so(self):
        assert trechos(_q(hora_de=23, hora_ate=23)) == [(_t(9, 23), _t(10, 0))]

    def test_so_hora_inicial_vai_ate_o_fim_do_dia(self):
        assert trechos(_q(hora_de=20)) == [(_t(9, 20), _t(10, 0))]

    def test_trechos_ordenados_e_sem_sobreposicao(self):
        resultado = trechos(_q(data_fim=date(2027, 1, 20), hora_de=21, hora_ate=4))
        for (ini_a, fim_a), (ini_b, _) in zip(resultado, resultado[1:]):
            assert ini_a < fim_a < ini_b
