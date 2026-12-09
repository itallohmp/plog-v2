"""Concorrencia de blocos: pico, curva e reamostragem (feature base-sessoes, T6)."""

import random
from datetime import datetime, timedelta

from app.schemas.flow import SeriePonto
from app.services.concorrencia import curva, pico, reamostrar

T0 = datetime(2026, 12, 9, 10, 0)


def _m(minuto):
    return T0 + timedelta(minutes=minuto)


def _pico_forca_bruta(intervalos, horizonte):
    """Maior numero de intervalos [a, f) ativos num mesmo instante (f=None: sem fim)."""
    instantes = {a for a, _ in intervalos} | {f for _, f in intervalos if f is not None}
    melhor = 0
    for t in instantes:
        ativos = sum(1 for a, f in intervalos if a <= t and (f is None or t < f))
        melhor = max(melhor, ativos)
    return melhor


class TestPico:
    def test_vazio(self):
        assert pico([]) == 0

    def test_fecha_antes_de_abrir_no_empate(self):
        assert pico([(_m(0), _m(2)), (_m(2), _m(4))]) == 1

    def test_aberto_sem_fechamento_fica_ativo_ate_o_fim(self):
        # O aberto as 0 ainda conta quando o outro abre as 50.
        assert pico([(_m(0), None), (_m(50), _m(51))]) == 2

    def test_bate_com_a_forca_bruta(self):
        sorteio = random.Random(20261209)
        for _ in range(200):
            intervalos = []
            for _ in range(sorteio.randint(0, 12)):
                a = sorteio.randint(0, 30)
                f = None if sorteio.random() < 0.2 else a + sorteio.randint(0, 10)
                intervalos.append((_m(a), None if f is None else _m(f)))
            assert pico(intervalos) == _pico_forca_bruta(intervalos, 60), intervalos


class TestCurva:
    def test_sem_intervalos(self):
        assert curva([]) == {
            "pontos": [], "inicio": None, "fim": None, "pico": (0, None), "truncada": False,
        }

    def test_um_ponto_por_instante_com_a_quebra_por_protocolo(self):
        dados = curva([(_m(0), _m(2), "TCP"), (_m(2), _m(4), "UDP"), (_m(1), None, "ICMP")])

        assert [(p.t, p.total, p.tcp, p.udp, p.icmp) for p in dados["pontos"]] == [
            (_m(0).isoformat(), 1, 1, 0, 0),
            (_m(1).isoformat(), 2, 1, 0, 1),
            (_m(2).isoformat(), 2, 0, 1, 1),  # TCP fecha e UDP abre no mesmo instante
            (_m(4).isoformat(), 1, 0, 0, 1),  # o ICMP aberto segue ate a direita
        ]
        assert dados["pico"] == (2, _m(1).isoformat())
        assert dados["inicio"] == _m(0).isoformat() and dados["fim"] == _m(4).isoformat()
        assert dados["truncada"] is False

    def test_maximo_da_curva_e_o_pico(self):
        intervalos = [(_m(i), _m(i + 5), "TCP") for i in range(0, 20, 2)]
        dados = curva(intervalos)
        assert dados["pico"][0] == pico([(a, f) for a, f, _ in intervalos])
        assert max(p.total for p in dados["pontos"]) == dados["pico"][0]

    def test_curva_longa_e_reamostrada(self):
        intervalos = [(_m(i), _m(i) + timedelta(seconds=30), "TCP") for i in range(50)]
        dados = curva(intervalos, max_pontos=10)
        assert dados["truncada"] is True
        assert len(dados["pontos"]) <= 12
        assert dados["pico"] == (1, _m(0).isoformat())


class TestReamostrar:
    def _pontos(self, totais):
        return [SeriePonto(t=_m(i).isoformat(), total=v, tcp=v, udp=0, icmp=0) for i, v in enumerate(totais)]

    def test_curta_fica_igual(self):
        pontos = self._pontos([1, 2, 3])
        assert reamostrar(pontos, 3) == pontos

    def test_mantem_o_maior_de_cada_balde_e_as_pontas(self):
        pontos = self._pontos([1, 9, 2, 3, 8, 1, 0, 4, 1, 2])
        resultado = reamostrar(pontos, 3)  # baldes de 4
        # baldes [1,9,2,3] [8,1,0,4] [1,2] -> 9, 8, 2; o primeiro ponto (1) volta na frente
        assert [p.total for p in resultado] == [1, 9, 8, 2]
        assert resultado[0].t == pontos[0].t and resultado[-1].t == pontos[-1].t
