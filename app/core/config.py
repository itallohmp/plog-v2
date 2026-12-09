import os

from dotenv import load_dotenv

load_dotenv()

API_PREFIX = os.getenv("PLOG_API_PREFIX", "/api")

ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "PLOG_ALLOWED_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if origin.strip()
]

# Origem dos flows (nfcapd + nfdump via SSH)
FLOW_ROUTE = os.getenv("PLOG_FLOW_ROUTE", "rj02bd01")
FLOW_REMOTE_DIR = os.getenv("PLOG_FLOW_REMOTE_DIR", f"/var/flows/{FLOW_ROUTE}").rstrip(
    "/"
)

# Estrutura remota: <FLOW_REMOTE_DIR>/<dia>/<hora>/<arquivos nfcapd>
FLOW_DAY_DIR_FORMAT = os.getenv("PLOG_FLOW_DAY_DIR_FORMAT", "%Y-%m-%d")

# Conexao SSH com o servidor de flows. Segredos somente via ambiente.
FLOW_SSH_HOST = os.getenv("PLOG_FLOW_SSH_HOST")
FLOW_SSH_PORT = int(os.getenv("PLOG_FLOW_SSH_PORT", "22"))
FLOW_SSH_USER = os.getenv("PLOG_FLOW_SSH_USER", "plog")
FLOW_SSH_KEY_PATH = os.getenv("PLOG_FLOW_SSH_KEY_PATH") or None
FLOW_SSH_PASSWORD = os.getenv("PLOG_FLOW_SSH_PASSWORD") or None
FLOW_SSH_KNOWN_HOSTS = os.getenv("PLOG_FLOW_SSH_KNOWN_HOSTS") or None
FLOW_SSH_TIMEOUT = int(os.getenv("PLOG_FLOW_SSH_TIMEOUT", "15"))

# Binario nfdump no servidor remoto e timeout de execucao.
NFDUMP_BIN = os.getenv("PLOG_NFDUMP_BIN", "nfdump")
NFDUMP_TIMEOUT = int(os.getenv("PLOG_NFDUMP_TIMEOUT", "120"))

FLOW_LOCAL_PATH = os.getenv("PLOG_FLOW_LOCAL_PATH") or None

# Resolucao de sessoes NAT abertas (create sem delete na janela consultada).
# Quando ligado, o service consulta o nfdump filtrado pelas chaves pendentes
# no range (dia seguinte -> hoje) para descobrir se ja fecharam. Desligavel
# porque a sintaxe de filtro NAT do nfdump varia por versao e precisa ser
# confirmada contra o binario do servidor antes de ser confiavel.
NAT_LOOKAHEAD_ATIVO = os.getenv("PLOG_NAT_LOOKAHEAD", "1") not in ("0", "false", "False")
# Teto de chaves pendentes por consulta, para nao gerar expressao gigante.
NAT_LOOKAHEAD_MAX_CHAVES = int(os.getenv("PLOG_NAT_LOOKAHEAD_MAX_CHAVES", "200"))
# Teto de dias verificados adiante. O nfdump 1.7.8 nao aceita range sobre
# diretorios de dia (`-R d1:d2`), entao o lookahead le um dia por vez com
# `-R <dia>` (filtrado, barato). O teto limita o custo; sessoes ainda abertas
# apos ele ficam com verificado_ate = ultimo dia checado.
NAT_LOOKAHEAD_MAX_DIAS = int(os.getenv("PLOG_NAT_LOOKAHEAD_MAX_DIAS", "3"))

# Espelho do lookahead, mas PARA TRAS. Quando um delete aparece na janela sem o
# create correspondente (o create ocorreu ANTES do primeiro dia consultado), a
# sessao fica "parcial" (fechada, mas sem abertura). Ligado, o service consulta
# os dias anteriores filtrado pela chave para achar o create e completar a
# sessao (abertura + duracao). Mesma mecanica e seguranca do lookahead; reutiliza
# NAT_LOOKAHEAD_MAX_CHAVES como teto de chaves. Desligavel pelo mesmo motivo.
NAT_LOOKBEHIND_ATIVO = os.getenv("PLOG_NAT_LOOKBEHIND", "1") not in ("0", "false", "False")
# Teto de dias verificados para tras, antes do primeiro dia da janela.
NAT_LOOKBEHIND_MAX_DIAS = int(os.getenv("PLOG_NAT_LOOKBEHIND_MAX_DIAS", "3"))

NFDUMP_LOCAL_BIN = os.getenv("PLOG_NFDUMP_LOCAL_BIN", "nfdump")
FLOW_NFCAPD_PREFIX = os.getenv("PLOG_FLOW_NFCAPD_PREFIX", "nfcapd")

# Anomalia de blocos: IP local que mantem muitos blocos de porta ativos ao
# mesmo tempo pode ser sub-provedor / NAT atras de NAT. O normal e ~1 bloco por
# protocolo (~3 no total). LIMIAR = total de blocos simultaneos (pico) a partir
# do qual o IP entra no relatorio; ajustavel por env e por parametro na consulta.
ANOMALIA_LIMIAR = int(os.getenv("PLOG_ANOMALIA_LIMIAR", "6"))
# Teto de IPs retornados no ranking (os mais criticos primeiro).
ANOMALIA_TOP_N = int(os.getenv("PLOG_ANOMALIA_TOP_N", "100"))
# Piso do ranking do dashboard: pico minimo para um IP aparecer na lista,
# mesmo que abaixo do limiar de anomalia. Mantem o ranking util em dia calmo
# (mostra os maiores consumidores) sem listar os IPs de 1 bloco (o normal).
ANOMALIA_RANKING_MIN = int(os.getenv("PLOG_ANOMALIA_RANKING_MIN", "2"))

# Base de sessoes NAT (feature base-sessoes, AD-007). Um coletor grava cada
# sessao ao abrir e o fechamento ao fechar, num PostgreSQL proprio; a busca le
# dali. Usuarios continuam no SQLite.
SESSOES_DATABASE_URL = os.getenv("PLOG_SESSOES_DATABASE_URL") or None
# De onde a busca le: "base" (PostgreSQL) ou "nfdump" (caminho antigo, com
# lookahead/lookbehind), para voltar atras enquanto a carga inicial roda.
BUSCA_FONTE = os.getenv("PLOG_BUSCA_FONTE", "base").strip().lower()
# Sessoes fechadas ha mais que isso sao apagadas; abertas nunca. O Marco Civil
# (art. 13) exige guardar registros de conexao por 1 ano: abaixo disso nao sobe.
RETENCAO_MESES = int(os.getenv("PLOG_RETENCAO_MESES", "12"))
# Teto de tempo de uma consulta da busca no banco, em segundos.
BUSCA_TIMEOUT_S = int(os.getenv("PLOG_BUSCA_TIMEOUT_S", "60"))
# Arquivos nfcapd processados por execucao do coletor (mantem cada execucao
# curta durante a carga inicial; o timer chama de novo ate zerar).
COLETOR_MAX_ARQUIVOS = int(os.getenv("PLOG_COLETOR_MAX_ARQUIVOS", "2000"))
# Intervalo de rotacao do nfcapd. O carimbo do nome marca o inicio do intervalo
# (confirmado no servidor), entao a base cobre ate carimbo + intervalo.
NFCAPD_INTERVALO_MIN = int(os.getenv("PLOG_NFCAPD_INTERVALO_MIN", "5"))
# Atraso, em minutos, a partir do qual o status do coletor marca "atrasado".
COLETOR_ATRASO_MAX_MIN = int(os.getenv("PLOG_COLETOR_ATRASO_MAX_MIN", "30"))
# Folga para a parcial vizinha: arquivos vizinhos se cruzam ~1 s, entao um
# delete pode ser processado antes do seu create. Um create completa a parcial
# da mesma chave que fechou ate esta quantidade de segundos depois dele.
COLETOR_FOLGA_S = int(os.getenv("PLOG_COLETOR_FOLGA_S", "60"))

if BUSCA_FONTE not in ("base", "nfdump"):
    raise RuntimeError(
        f"PLOG_BUSCA_FONTE invalido ({BUSCA_FONTE!r}): use 'base' ou 'nfdump'."
    )
if RETENCAO_MESES < 12:
    raise RuntimeError(
        f"PLOG_RETENCAO_MESES={RETENCAO_MESES} abaixo do minimo legal: os "
        "registros de conexao devem ser guardados por pelo menos 12 meses "
        "(Marco Civil da Internet, art. 13)."
    )

FLOW_PLOG_SECRET_KEY = os.getenv("PLOG_SECRET_KEY")
FLOW_ALGORITHM = os.getenv("PLOG_ALGORITHM", "HS256")
_expire_raw = os.getenv("PLOG_ACCESS_TOKEN_EXPIRE_MINUTES")

if not FLOW_PLOG_SECRET_KEY:
    raise RuntimeError("PLOG_SECRET_KEY env var is required but not set.")
if _expire_raw is None:
    raise RuntimeError(
        "PLOG_ACCESS_TOKEN_EXPIRE_MINUTES env var is required but not set."
    )

FLOW_ACCESS_TOKEN_EXPIRE_MINUTES = int(_expire_raw)
