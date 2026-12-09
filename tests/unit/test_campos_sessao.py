"""Campos da sessao usados pela tela e pelo coletor (feature base-sessoes, T3)."""

from app.parsers.campos_sessao import limites_bloco, preferir_protocolo, protocolo_preferido


def _ev(proto=None, **campos):
    evento = dict(campos)
    if proto is not None:
        evento["proto"] = proto
    return evento


class TestProtocoloPreferido:
    def test_usa_o_primeiro_quando_ja_e_nomeado(self):
        assert protocolo_preferido(_ev(6), _ev(17)) == "TCP"

    def test_create_com_zero_usa_o_do_delete(self):
        # Alocacao de bloco: o create vem com proto 0 e o delete com o real.
        assert protocolo_preferido(_ev(0), _ev(0), _ev(17)) == "UDP"

    def test_sem_nenhum_nomeado_fica_o_do_primeiro(self):
        assert protocolo_preferido(_ev(0), _ev(47)) == "0"

    def test_ignora_eventos_ausentes(self):
        assert protocolo_preferido(None, _ev(1), None) == "ICMP"

    def test_sem_eventos_e_vazio(self):
        assert protocolo_preferido() == ""
        assert protocolo_preferido(None, None) == ""

    def test_preferir_por_nome(self):
        assert preferir_protocolo("0", "TCP") == "TCP"
        assert preferir_protocolo("UDP", "TCP") == "UDP"
        assert preferir_protocolo("", "0") == "0"
        assert preferir_protocolo(None, "") == ""


class TestLimitesBloco:
    def test_inicio_mais_tamanho(self):
        # Producao: pblock_end vem 0, o fim sai do tamanho.
        assert limites_bloco(_ev(pblock_start=25600, pblock_size=512, pblock_end=0)) == (25600, 26111)

    def test_sem_tamanho_usa_o_fim_informado(self):
        assert limites_bloco(_ev(pblock_start=1024, pblock_end=1100)) == (1024, 1100)

    def test_fim_ausente_vira_o_inicio(self):
        assert limites_bloco(_ev(pblock_start=1024)) == (1024, 1024)

    def test_fim_menor_que_o_inicio_vira_o_inicio(self):
        assert limites_bloco(_ev(pblock_start=1024, pblock_end=0)) == (1024, 1024)
        assert limites_bloco(_ev(pblock_start=1024, pblock_size=0)) == (1024, 1024)

    def test_sem_inicio_nao_ha_bloco(self):
        assert limites_bloco(_ev(pblock_size=512, pblock_end=600)) == (None, None)
        assert limites_bloco(_ev(pblock_start="abc", pblock_size=512)) == (None, None)


class TestFlowServiceDelega:
    def test_sessao_exibida_usa_o_protocolo_do_delete(self):
        # Edge case da spec sessoes-nat ("protocolo do par"), antes sem teste direto.
        from datetime import datetime

        from app.parsers.nat_session import Sessao
        from app.services.flow_service import _montar_sessao

        create = {"proto": 0, "src4_addr": "100.64.0.10", "t_event": "2026-12-09T10:00:00"}
        delete = {"proto": 17, "src4_addr": "100.64.0.10", "t_event": "2026-12-09T10:05:00"}
        sessao = Sessao(
            chave=None, status="fechada", ancora=create,
            abertura=datetime(2026, 12, 9, 10), fechamento=datetime(2026, 12, 9, 10, 5),
            evento_create=create, evento_delete=delete,
        )

        assert _montar_sessao(sessao).protocolo == "UDP"
