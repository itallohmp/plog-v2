"""Anomalias e serie no PostgreSQL (feature base-sessoes, T11; BASE-13).

O oraculo e o concorrencia.pico (T6) sobre os mesmos intervalos recortados.
"""

import random
from collections import defaultdict
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from app.repositories.sessao_repository import FiltroBase, SessaoRepository
from app.services.concorrencia import curva, pico

NAT, ROTEADOR = "203.0.113.10", "172.16.2.1"
A, B = "100.64.0.10", "100.64.0.11"
DIA_15 = [(datetime(2026, 11, 15), datetime(2026, 11, 16))]


def _h(h, m=0, dia=15, mes=11):
    return datetime(2026, mes, dia, h, m)


@pytest.fixture
def repo(banco_sessoes):
    return SessaoRepository(banco_sessoes)


@pytest.fixture
def inserir(banco_sessoes):
    def _inserir(abertura=None, fechamento=None, origem=A, protocolo="TCP", status=None, parcial=False,
                 nat=NAT, roteador=ROTEADOR, bloco=25600):
        if status is None:
            status = "aberta" if fechamento is None else "fechada"
        with banco_sessoes.begin() as cx:
            cx.execute(
                text("INSERT INTO sessoes (status, roteador, origem, ip_nat, bloco_inicio, bloco_tamanho, bloco_fim, "
                     "protocolo, abertura, fechamento, parcial) VALUES (:st, :r, :o, :n, :b, 512, :b + 511, :p, :a, :f, :pa)"),
                {"st": status, "r": roteador, "o": origem, "n": nat, "b": bloco, "p": protocolo,
                 "a": abertura, "f": fechamento, "pa": parcial},
            )
    return _inserir


def _por_origem(linhas):
    return {l.origem: l for l in linhas}


class TestPico:
    def test_pico_por_protocolo_e_total(self, repo, inserir):
        inserir(_h(1), _h(5))
        inserir(_h(2), _h(3))
        inserir(_h(2, 30), _h(4), protocolo="UDP")
        inserir(_h(6), _h(7), protocolo="ICMP")

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=1)

        assert (linha.origem, linha.nat, linha.roteador) == (A, NAT, ROTEADOR)
        assert linha.por_protocolo == {"TCP": (0, 2), "UDP": (0, 1), "ICMP": (0, 1)}
        assert (linha.total_pico, linha.total_abertas) == (3, 0)

    def test_empate_fecha_antes_de_abrir(self, repo, inserir):
        inserir(_h(10), _h(11))
        inserir(_h(11), _h(12))

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=1)

        assert linha.total_pico == 1 == pico([(_h(10), _h(11)), (_h(11), _h(12))])

    def test_aberta_meses_antes_conta_so_dentro_da_janela(self, repo, inserir):
        # Fora do recorte, as tres se sobrepoem (pico 3); dentro do dia 15, so duas.
        inserir(_h(8, mes=9, dia=1), _h(9, dia=15))
        inserir(_h(8, mes=9, dia=2), _h(23, dia=14))
        inserir(_h(10), None)

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=1)

        assert linha.total_pico == 1 and linha.total_abertas == 1

    def test_abertas_por_protocolo_indefinidas_e_parciais_fora_do_pico(self, repo, inserir):
        inserir(_h(1), None)
        inserir(_h(2), None, protocolo="UDP")
        inserir(_h(3), None, protocolo="UDP")
        inserir(None, _h(4), parcial=True)
        inserir(None, _h(4, 30), parcial=True)
        inserir(_h(5), _h(5), status="indefinida")

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=1)

        assert linha.por_protocolo == {"TCP": (1, 1), "UDP": (2, 2)}
        assert (linha.total_abertas, linha.total_pico) == (3, 3)

    def test_piso_e_ordem(self, repo, inserir):
        for h in (1, 2):
            inserir(_h(h), _h(10), origem=A)
        for h in (1, 2, 3):
            inserir(_h(h), _h(10), origem=B)
        inserir(_h(1), _h(2), origem="100.64.0.12")

        assert [l.origem for l in repo.anomalias(FiltroBase(DIA_15), piso=2)] == [B, A]
        assert [l.origem for l in repo.anomalias(FiltroBase(DIA_15), piso=3)] == [B]

    def test_abertas_seguem_ativas_ate_o_fim_da_janela(self, repo, inserir):
        # Uma aberta conta no pico ate o fim da janela, entao pico >= abertas.
        inserir(_h(1), None, protocolo="TCP")
        inserir(_h(20), None, protocolo="UDP")
        inserir(_h(2), _h(3))

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=2)

        assert (linha.total_abertas, linha.total_pico) == (2, 2)

    def test_nat_e_roteador_vem_da_sessao_mais_antiga(self, repo, inserir):
        # Como no FlowService: a primeira sessao da origem, em ordem de tempo.
        inserir(_h(5), _h(6), nat="203.0.113.20", roteador="172.16.2.2")
        inserir(_h(1), _h(2), nat="203.0.113.21", roteador="172.16.2.3")

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=1)

        assert (linha.nat, linha.roteador) == ("203.0.113.21", "172.16.2.3")

    def test_filtro_de_ip_restringe(self, repo, inserir):
        inserir(_h(1), _h(2), origem=A)
        inserir(_h(1), _h(2), origem=B, nat="203.0.113.99")

        assert [l.origem for l in repo.anomalias(FiltroBase(DIA_15, ip="203.0.113.99"), piso=1)] == [B]

    def test_varios_trechos_nao_contam_o_intervalo_entre_eles(self, repo, inserir):
        # Dentro de cada trecho so uma esta ativa; no meio (fora da janela) as duas.
        inserir(_h(9), _h(12))
        inserir(_h(11), _h(15))
        trechos = [(_h(9), _h(10)), (_h(14), _h(15))]

        (linha,) = repo.anomalias(FiltroBase(trechos), piso=1)

        assert linha.total_pico == 1

    def test_janela_vazia(self, repo):
        assert repo.anomalias(FiltroBase(DIA_15), piso=1) == []


def _recortar(sessoes, trechos):
    for s in sessoes:
        if s["status"] == "indefinida" or s["abertura"] is None:
            continue
        for i, e in trechos:
            fim = s["fechamento"] if s["fechamento"] is not None else datetime.max
            if s["abertura"] < e and fim >= i:
                yield s, (max(s["abertura"], i), min(fim, e))


def test_sorteio_igual_ao_oraculo(repo, inserir, banco_sessoes):
    sorteio = random.Random(20261209)
    origens = [f"100.64.0.{n}" for n in range(10, 14)]
    for rodada in range(150):
        with banco_sessoes.begin() as cx:
            cx.execute(text("TRUNCATE sessoes RESTART IDENTITY"))
        base = datetime(2026, 11, 15)
        sessoes = []
        for _ in range(sorteio.randint(0, 12)):
            abertura = base + timedelta(minutes=sorteio.randint(-600, 1500))
            tipo = sorteio.random()
            s = {"origem": sorteio.choice(origens), "protocolo": sorteio.choice(["TCP", "UDP", "ICMP"]),
                 "abertura": abertura, "fechamento": abertura + timedelta(minutes=sorteio.choice([0, 1, 30, 90, 600])),
                 "status": "fechada", "parcial": False}
            if tipo < 0.2:
                s.update(fechamento=None, status="aberta")
            elif tipo < 0.3:
                s.update(abertura=None, parcial=True)
            elif tipo < 0.35:
                s.update(fechamento=abertura, status="indefinida")
            sessoes.append(s)
            inserir(**s)
        if sorteio.random() < 0.5:
            trechos = DIA_15
        else:
            trechos = [(base + timedelta(hours=2), base + timedelta(hours=5)), (base + timedelta(hours=9), base + timedelta(hours=10))]

        intervalos = defaultdict(lambda: defaultdict(list))
        for s, intervalo in _recortar(sessoes, trechos):
            intervalos[s["origem"]][s["protocolo"]].append(intervalo)
        tocadas = defaultdict(lambda: defaultdict(int))
        for s in sessoes:
            if s["status"] == "indefinida":
                continue
            fim = s["fechamento"] if s["fechamento"] is not None else datetime.max
            ini = s["abertura"] if s["abertura"] is not None else datetime.min
            if any(ini < e and fim >= i for i, e in trechos):
                tocadas[s["origem"]][s["protocolo"]] += s["status"] == "aberta"
        esperado = {}
        for origem, por_proto in tocadas.items():
            total_pico = pico([iv for lista in intervalos[origem].values() for iv in lista])
            total_abertas = sum(por_proto.values())
            if total_pico >= 1 or total_abertas >= 1:
                esperado[origem] = (
                    {p: (a, pico(intervalos[origem][p])) for p, a in por_proto.items()},
                    total_abertas,
                    total_pico,
                )

        obtido = {l.origem: (l.por_protocolo, l.total_abertas, l.total_pico)
                  for l in repo.anomalias(FiltroBase(trechos), piso=1)}
        assert obtido == esperado, f"rodada {rodada}: {sessoes}"

        for origem in origens:
            serie = curva(repo.intervalos_da_origem(FiltroBase(trechos), origem))
            assert serie["pico"][0] == esperado.get(origem, (None, None, 0))[2], f"rodada {rodada} serie {origem}"


class TestIntervalosDaOrigem:
    def test_so_da_origem_pedida_e_recortados(self, repo, inserir):
        inserir(_h(8, mes=9, dia=1), _h(9), origem=A)
        inserir(_h(10), _h(11), origem=A, protocolo="UDP")
        inserir(_h(10), _h(11), origem=B)
        inserir(_h(12), _h(12), origem=A, status="indefinida")
        inserir(None, _h(13), origem=A, parcial=True)

        assert repo.intervalos_da_origem(FiltroBase(DIA_15), A) == [
            (_h(0), _h(9), "TCP"),
            (_h(10), _h(11), "UDP"),
        ]

    def test_aberta_segue_sem_fechamento_no_ultimo_trecho(self, repo, inserir):
        inserir(_h(9, 30), None)
        inserir(_h(9, 45), _h(16, dia=16))
        trechos = [(_h(9), _h(10)), (_h(14), _h(15))]

        assert repo.intervalos_da_origem(FiltroBase(trechos), A) == [
            (_h(9, 30), _h(10), "TCP"),
            (_h(9, 45), _h(10), "TCP"),
            (_h(14), None, "TCP"),
            (_h(14), None, "TCP"),
        ]

    def test_pico_da_serie_bate_com_o_ranking(self, repo, inserir):
        inserir(_h(8, mes=9, dia=1), _h(9))
        inserir(_h(8, mes=9, dia=2), _h(10))
        inserir(_h(9, 30), None, protocolo="UDP")

        (linha,) = repo.anomalias(FiltroBase(DIA_15), piso=1)
        serie = curva(repo.intervalos_da_origem(FiltroBase(DIA_15), A))

        # As 9:30 a primeira ja fechou (9:00): ativas so a segunda e a UDP.
        assert serie["pico"][0] == linha.total_pico == 2
