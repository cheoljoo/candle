"""candle — stock backtest pipeline."""

__version__ = "0.2.0"

from .env import load_env as _load_env

_load_env()  # 프로젝트 루트 .env → os.environ (KRX_ID/KRX_PW 등, pykrx 가 환경변수로 읽음)

from .storage.hub import install_krx as _install_krx

_install_krx()  # KRX 요청은 hub 의 공용 관문(간격·하루 상한·차단 중지)을 지난다
