"""Fontes de arquivos nfcapd do coletor (feature base-sessoes, T7)."""

import json
import socket
from datetime import datetime
from unittest.mock import MagicMock

import paramiko
import pytest

from app.coletor.fonte import (
    ArquivoIlegivelError,
    ArquivoNfcapd,
    FonteIndisponivelError,
    FonteLocal,
    FonteSSH,
    carimbo_do_nome,
)
from app.repositories.flow_repository import FlowQueryError

EVENTO = {"type": "EVENT", "nat_event": "NAT translation create", "t_event": "2026-12-09T10:59:59.594"}


def _arquivo(raiz, dia, hora, nome, conteudo="[]"):
    pasta = raiz / dia / hora
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / nome
    caminho.write_text(conteudo, encoding="utf-8")
    return caminho


class TestNome:
    @pytest.mark.parametrize(
        "nome, esperado",
        [
            ("nfcapd.202612091100", datetime(2026, 12, 9, 11, 0)),
            ("nfcapd.202612091105.json", datetime(2026, 12, 9, 11, 5)),
            ("nfcapd.current.12345", None),
            ("nfcapd.20261209110", None),  # 11 digitos
            ("nfcapd.2026120911000", None),  # 13 digitos
            ("nfcapd.202612091100.tmp", None),
            ("xnfcapd.202612091100", None),
            ("nfcapd.202613091100", None),  # mes 13
            ("nfcapd.202612091100\n", None),
        ],
    )
    def test_so_nomes_de_arquivo_fechado(self, nome, esperado):
        assert carimbo_do_nome(nome, "nfcapd") == esperado


class TestFonteLocal:
    def test_lista_em_ordem_atravessando_dias_e_horas(self, tmp_path):
        _arquivo(tmp_path, "2026-12-09", "00", "nfcapd.202612090000.json")
        _arquivo(tmp_path, "2026-12-08", "23", "nfcapd.202612082355.json")
        _arquivo(tmp_path, "2026-12-08", "23", "nfcapd.202612082350.json")
        _arquivo(tmp_path, "2026-12-08", "09", "nfcapd.202612080900.json")

        carimbos = [a.carimbo for a in FonteLocal(tmp_path, prefixo="nfcapd").listar()]

        assert carimbos == [
            datetime(2026, 12, 8, 9, 0),
            datetime(2026, 12, 8, 23, 50),
            datetime(2026, 12, 8, 23, 55),
            datetime(2026, 12, 9, 0, 0),
        ]

    def test_ignora_arquivo_corrente_e_lixo(self, tmp_path):
        _arquivo(tmp_path, "2026-12-09", "11", "nfcapd.202612091100.json")
        _arquivo(tmp_path, "2026-12-09", "11", "nfcapd.current.4242")
        _arquivo(tmp_path, "2026-12-09", "11", "leia-me.txt")
        _arquivo(tmp_path, "2026-12-09", "ab", "nfcapd.202612091105.json")  # pasta de hora invalida
        _arquivo(tmp_path, "lixo", "11", "nfcapd.202612091110.json")  # pasta de dia invalida

        nomes = [a.caminho.rsplit("/", 1)[-1] for a in FonteLocal(tmp_path, prefixo="nfcapd").listar()]

        assert nomes == ["nfcapd.202612091100.json"]

    def test_desde_filtra_pelo_carimbo(self, tmp_path):
        _arquivo(tmp_path, "2026-12-08", "23", "nfcapd.202612082355.json")
        _arquivo(tmp_path, "2026-12-09", "11", "nfcapd.202612091055.json")
        _arquivo(tmp_path, "2026-12-09", "11", "nfcapd.202612091100.json")

        lista = FonteLocal(tmp_path, prefixo="nfcapd").listar(datetime(2026, 12, 9, 11, 0))

        assert [a.carimbo for a in lista] == [datetime(2026, 12, 9, 11, 0)]

    def test_pasta_de_dia_vazia_e_pulada(self, tmp_path):
        (tmp_path / "2026-12-08").mkdir()
        (tmp_path / "2026-12-09" / "10").mkdir(parents=True)
        _arquivo(tmp_path, "2026-12-10", "00", "nfcapd.202612100000.json")

        assert len(FonteLocal(tmp_path, prefixo="nfcapd").listar()) == 1

    def test_raiz_inexistente_e_fonte_indisponivel(self, tmp_path):
        with pytest.raises(FonteIndisponivelError):
            FonteLocal(tmp_path / "nao-existe", prefixo="nfcapd").listar()

    def test_le_os_eventos_do_json(self, tmp_path):
        caminho = _arquivo(tmp_path, "2026-12-09", "11", "nfcapd.202612091100.json", json.dumps([EVENTO]))
        arquivo = ArquivoNfcapd(datetime(2026, 12, 9, 11), caminho.as_posix())

        assert FonteLocal(tmp_path).ler(arquivo) == [EVENTO]

    def test_json_invalido_e_arquivo_ilegivel(self, tmp_path):
        caminho = _arquivo(tmp_path, "2026-12-09", "11", "nfcapd.202612091100.json", "{nao e json")
        arquivo = ArquivoNfcapd(datetime(2026, 12, 9, 11), caminho.as_posix())

        with pytest.raises(ArquivoIlegivelError):
            FonteLocal(tmp_path).ler(arquivo)

    def test_arquivo_que_sumiu_e_ilegivel(self, tmp_path):
        arquivo = ArquivoNfcapd(datetime(2026, 12, 9, 11), (tmp_path / "nfcapd.202612091100.json").as_posix())

        with pytest.raises(ArquivoIlegivelError):
            FonteLocal(tmp_path).ler(arquivo)


class _SftpFalso:
    """Arvore remota em memoria: {pasta: [nomes]}; pasta ausente -> FileNotFoundError."""

    def __init__(self, arvore, erro=None):
        self.arvore = arvore
        self.erro = erro
        self.listados = []

    def listdir(self, caminho):
        self.listados.append(caminho)
        if self.erro is not None:
            raise self.erro
        if caminho not in self.arvore:
            raise FileNotFoundError(2, "No such file", caminho)
        return list(self.arvore[caminho])

    def close(self):
        pass


def _fonte_ssh(arvore=None, *, sftp_erro=None, conectar_erro=None, saida="[]", status=0):
    repo = MagicMock()
    cliente = MagicMock()
    sftp = _SftpFalso(arvore or {}, sftp_erro)
    cliente.open_sftp.return_value = sftp
    if conectar_erro is not None:
        repo._connect.side_effect = conectar_erro
    else:
        repo._connect.return_value = cliente

    def _exec(cliente_, comando, contexto):
        repo.comandos.append(comando)
        if status != 0:
            raise FlowQueryError(f"nfdump falhou em {contexto}: erro")
        if isinstance(saida, Exception):
            raise saida
        from app.repositories.flow_repository import FlowRepository

        return FlowRepository._parse_nfdump_json(saida)

    repo.comandos = []
    repo._exec_nfdump.side_effect = _exec
    return FonteSSH("/var/flows/rota", repo=repo, prefixo="nfcapd"), repo, sftp


class TestFonteSSH:
    ARVORE = {
        "/var/flows/rota": ["2026-12-09", "2026-12-08", "lixo"],
        "/var/flows/rota/2026-12-08": ["23"],
        "/var/flows/rota/2026-12-08/23": ["nfcapd.202612082355"],
        "/var/flows/rota/2026-12-09": ["00", "11"],
        "/var/flows/rota/2026-12-09/00": ["nfcapd.202612090000"],
        "/var/flows/rota/2026-12-09/11": ["nfcapd.202612091105", "nfcapd.202612091100", "nfcapd.current.99"],
    }

    def test_lista_em_ordem_pelo_sftp(self):
        fonte, _, _ = _fonte_ssh(self.ARVORE)

        assert [a.caminho for a in fonte.listar()] == [
            "/var/flows/rota/2026-12-08/23/nfcapd.202612082355",
            "/var/flows/rota/2026-12-09/00/nfcapd.202612090000",
            "/var/flows/rota/2026-12-09/11/nfcapd.202612091100",
            "/var/flows/rota/2026-12-09/11/nfcapd.202612091105",
        ]

    def test_desde_nao_lista_dias_anteriores(self):
        fonte, _, sftp = _fonte_ssh(self.ARVORE)

        lista = fonte.listar(datetime(2026, 12, 9, 11, 0))

        assert [a.carimbo for a in lista] == [datetime(2026, 12, 9, 11, 0), datetime(2026, 12, 9, 11, 5)]
        assert "/var/flows/rota/2026-12-08" not in sftp.listados

    def test_pasta_de_dia_que_sumiu_e_pulada(self):
        arvore = dict(self.ARVORE)
        del arvore["/var/flows/rota/2026-12-08"]
        fonte, _, _ = _fonte_ssh(arvore)

        assert len(fonte.listar()) == 3

    def test_ler_usa_nfdump_r_com_o_caminho_escapado(self):
        fonte, repo, _ = _fonte_ssh(saida=json.dumps([EVENTO]))
        arquivo = ArquivoNfcapd(datetime(2026, 12, 9, 11), "/var/flows/rota/2026-12-09/11/nfcapd.202612091100; reboot")

        assert fonte.ler(arquivo) == [EVENTO]
        assert repo.comandos == ["nfdump -r '/var/flows/rota/2026-12-09/11/nfcapd.202612091100; reboot' -o json"]

    def test_no_matching_flows_e_lista_vazia(self):
        fonte, _, _ = _fonte_ssh(saida="[\nNo matching flows\n]")

        assert fonte.ler(ArquivoNfcapd(datetime(2026, 12, 9, 11), "/x/nfcapd.202612091100")) == []

    def test_conexao_recusada_e_fonte_indisponivel(self):
        fonte, _, _ = _fonte_ssh(conectar_erro=FlowQueryError("Falha na conexao SSH: recusada"))

        with pytest.raises(FonteIndisponivelError):
            fonte.listar()

    def test_timeout_de_rede_e_fonte_indisponivel(self):
        fonte, _, _ = _fonte_ssh(conectar_erro=socket.timeout("timed out"))

        with pytest.raises(FonteIndisponivelError):
            fonte.listar()

    def test_queda_no_sftp_e_fonte_indisponivel(self):
        fonte, _, _ = _fonte_ssh(self.ARVORE, sftp_erro=paramiko.SSHException("Socket is closed"))

        with pytest.raises(FonteIndisponivelError):
            fonte.listar()

    def test_raiz_remota_inexistente_e_fonte_indisponivel(self):
        fonte, _, _ = _fonte_ssh({})

        with pytest.raises(FonteIndisponivelError):
            fonte.listar()

    def test_queda_durante_a_leitura_e_fonte_indisponivel(self):
        fonte, _, _ = _fonte_ssh(saida=EOFError())

        with pytest.raises(FonteIndisponivelError):
            fonte.ler(ArquivoNfcapd(datetime(2026, 12, 9, 11), "/x/nfcapd.202612091100"))

    def test_nfdump_com_erro_e_arquivo_ilegivel(self):
        fonte, _, _ = _fonte_ssh(status=1)

        with pytest.raises(ArquivoIlegivelError):
            fonte.ler(ArquivoNfcapd(datetime(2026, 12, 9, 11), "/x/nfcapd.202612091100"))

    def test_json_invalido_e_arquivo_ilegivel(self):
        fonte, _, _ = _fonte_ssh(saida="{quebrado\nlixo")

        with pytest.raises(ArquivoIlegivelError):
            fonte.ler(ArquivoNfcapd(datetime(2026, 12, 9, 11), "/x/nfcapd.202612091100"))

    def test_reaproveita_a_conexao_no_ciclo(self):
        fonte, repo, _ = _fonte_ssh(self.ARVORE)

        fonte.listar()
        fonte.ler(ArquivoNfcapd(datetime(2026, 12, 9, 11), "/x/nfcapd.202612091100"))

        assert repo._connect.call_count == 1
