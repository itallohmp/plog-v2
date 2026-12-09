"""De onde o coletor le os arquivos nfcapd: servidor de flows (SSH) ou pasta local.

Arvore nos dois casos: <raiz>/<AAAA-MM-DD>/<hh>/<prefixo>.AAAAMMDDhhmm, com
horas de dois digitos (00-23). O carimbo do nome marca o INICIO do intervalo de
5 min (confirmado na T0). So entram nomes que casam exatamente o padrao: o
arquivo em gravacao (`nfcapd.current.*`) e qualquer outro ficam de fora.

Dois erros, tratados de forma diferente pelo ciclo:
- FonteIndisponivelError: a fonte inteira caiu (SSH fora, pasta raiz ausente).
  Nao e culpa do arquivo: nao conta tentativa.
- ArquivoIlegivelError: aquele arquivo nao pode ser lido (nfdump falhou, JSON
  invalido). Conta tentativa; na 3a o arquivo vira `falhou`.
"""

import re
import shlex
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import paramiko

from app.core import config
from app.repositories.flow_repository import FlowQueryError, FlowRepository


class FonteIndisponivelError(RuntimeError):
    """A fonte de arquivos inteira esta inacessivel (nao conta tentativa)."""


class ArquivoIlegivelError(RuntimeError):
    """Um arquivo especifico nao pode ser lido (conta tentativa)."""


@dataclass(frozen=True, order=True)
class ArquivoNfcapd:
    """Arquivo rotacionado. Ordena pelo carimbo (e pelo caminho no empate)."""

    carimbo: datetime
    caminho: str


def _padrao(prefixo: str) -> "re.Pattern[str]":
    # Casamento do nome INTEIRO (fullmatch): `$` aceitaria um "\n" no fim.
    return re.compile(rf"{re.escape(prefixo)}\.(\d{{12}})(\.json)?")


def carimbo_do_nome(nome: str, prefixo: Optional[str] = None) -> Optional[datetime]:
    """Carimbo AAAAMMDDhhmm do nome, ou None se o nome nao e de um arquivo fechado."""
    casou = _padrao(prefixo or config.FLOW_NFCAPD_PREFIX).fullmatch(nome)
    if not casou:
        return None
    try:
        return datetime.strptime(casou.group(1), "%Y%m%d%H%M")
    except ValueError:
        return None


def _pasta_de_hora(nome: str) -> bool:
    return len(nome) == 2 and nome.isdigit() and int(nome) < 24


class _Arvore:
    """Percorre <raiz>/<dia>/<hora>/ com um `listar_pasta` que a subclasse fornece."""

    def __init__(self, raiz: str, prefixo: Optional[str] = None, formato_dia: Optional[str] = None):
        self.raiz = raiz.rstrip("/\\") or raiz
        self.prefixo = prefixo or config.FLOW_NFCAPD_PREFIX
        self.formato_dia = formato_dia or config.FLOW_DAY_DIR_FORMAT

    def _listar_pasta(self, caminho: str, obrigatoria: bool = False) -> List[str]:
        raise NotImplementedError

    def _juntar(self, *partes: str) -> str:
        return "/".join(partes)

    def listar(self, desde: Optional[datetime] = None) -> List[ArquivoNfcapd]:
        """Arquivos com carimbo >= desde (ou todos), em ordem cronologica."""
        arquivos: List[ArquivoNfcapd] = []
        for nome_dia in self._listar_pasta(self.raiz, obrigatoria=True):
            try:
                dia = datetime.strptime(nome_dia, self.formato_dia).date()
            except ValueError:
                continue
            if desde is not None and dia < desde.date():
                continue
            pasta_dia = self._juntar(self.raiz, nome_dia)
            for nome_hora in self._listar_pasta(pasta_dia):
                if not _pasta_de_hora(nome_hora):
                    continue
                pasta_hora = self._juntar(pasta_dia, nome_hora)
                for nome in self._listar_pasta(pasta_hora):
                    carimbo = carimbo_do_nome(nome, self.prefixo)
                    if carimbo is None or (desde is not None and carimbo < desde):
                        continue
                    arquivos.append(ArquivoNfcapd(carimbo=carimbo, caminho=self._juntar(pasta_hora, nome)))
        arquivos.sort()
        return arquivos


class FonteLocal(_Arvore):
    """Mesma arvore numa pasta local (desenvolvimento e testes).

    Aceita `nfcapd.AAAAMMDDhhmm.json` (saida do nfdump ja exportada) ou o
    binario nfcapd, lido com o nfdump local.
    """

    def __init__(self, raiz: Optional[str] = None, **kwargs):
        super().__init__(str(raiz or config.FLOW_LOCAL_PATH), **kwargs)
        self._repo = FlowRepository()

    def _listar_pasta(self, caminho: str, obrigatoria: bool = False) -> List[str]:
        pasta = Path(caminho)
        if not pasta.is_dir():
            if obrigatoria:
                raise FonteIndisponivelError(f"Pasta de flows nao encontrada: {caminho}")
            return []
        return sorted(item.name for item in pasta.iterdir())

    def ler(self, arquivo: ArquivoNfcapd) -> List[Dict[str, Any]]:
        caminho = Path(arquivo.caminho)
        try:
            if caminho.suffix.lower() == ".json":
                return self._repo._parse_nfdump_json(caminho.read_text(encoding="utf-8", errors="ignore"))
            return self._repo._run_local_nfdump(caminho)
        except (FlowQueryError, OSError) as exc:
            raise ArquivoIlegivelError(f"{arquivo.caminho}: {exc}") from exc

    def fechar(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.fechar()


# Falhas de rede/SSH: a fonte caiu, nao o arquivo.
_ERROS_DE_CONEXAO = (paramiko.SSHException, EOFError, OSError)


class FonteSSH(_Arvore):
    """Servidor de flows por SSH: SFTP para listar, `nfdump -r` para ler.

    Uma conexao por ciclo, aberta no primeiro uso e reaproveitada.
    """

    def __init__(self, raiz: Optional[str] = None, repo: Optional[FlowRepository] = None, **kwargs):
        super().__init__(raiz or config.FLOW_REMOTE_DIR, **kwargs)
        self._repo = repo or FlowRepository()
        self._cliente: Optional[paramiko.SSHClient] = None
        self._sftp = None

    def _conectar(self):
        if self._cliente is None:
            try:
                self._cliente = self._repo._connect()
                self._sftp = self._cliente.open_sftp()
            except (FlowQueryError,) + _ERROS_DE_CONEXAO as exc:
                self.fechar()
                raise FonteIndisponivelError(f"Servidor de flows inacessivel: {exc}") from exc
        return self._cliente, self._sftp

    def _listar_pasta(self, caminho: str, obrigatoria: bool = False) -> List[str]:
        _, sftp = self._conectar()
        try:
            return sorted(sftp.listdir(caminho))
        except FileNotFoundError as exc:
            if obrigatoria:
                raise FonteIndisponivelError(f"Pasta de flows nao encontrada: {caminho}") from exc
            return []
        except _ERROS_DE_CONEXAO as exc:
            raise FonteIndisponivelError(f"Falha ao listar {caminho}: {exc}") from exc

    def ler(self, arquivo: ArquivoNfcapd) -> List[Dict[str, Any]]:
        cliente, _ = self._conectar()
        comando = f"{shlex.quote(config.NFDUMP_BIN)} -r {shlex.quote(arquivo.caminho)} -o json"
        try:
            return self._repo._exec_nfdump(cliente, comando, contexto=arquivo.caminho)
        except FlowQueryError as exc:
            raise ArquivoIlegivelError(str(exc)) from exc
        except _ERROS_DE_CONEXAO as exc:
            raise FonteIndisponivelError(f"Conexao caiu lendo {arquivo.caminho}: {exc}") from exc

    def fechar(self) -> None:
        for recurso in (self._sftp, self._cliente):
            if recurso is not None:
                try:
                    recurso.close()
                except Exception:  # noqa: BLE001 - fechar nunca derruba o ciclo
                    pass
        self._sftp = self._cliente = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.fechar()
