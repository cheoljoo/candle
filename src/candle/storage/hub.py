"""공용 DB market-data-hub (`~/market-data-hub/data/hub.db`) 접근.

주식 수치(일봉·배당·시장 신호)는 hub 에 두고, 야후에서 받는 일은 hub 의 코드가 한다.
KRX(pykrx)에서 받는 코드는 candle 에 있고 저장만 hub 에 한다.
hub 위치는 `MARKET_DATA_HUB_DIR`(기본 `~/market-data-hub`).
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

PROJECT = "candle"
_local = threading.local()


def module():
    folder = Path(os.environ.get("MARKET_DATA_HUB_DIR") or Path.home() / "market-data-hub")
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    try:
        import market_data_hub
    except ImportError as error:
        raise RuntimeError(f"market-data-hub 가 필요합니다: {folder} 에 clone 하거나 MARKET_DATA_HUB_DIR 를 지정하세요") from error
    return market_data_hub


def hub():
    """프로세스·스레드마다 연결 하나 (sqlite 연결은 fork 를 넘겨 쓰면 안 된다)."""
    found = module()
    key = (os.getpid(), str(found.default_db()))
    cache = _local.__dict__.setdefault("hubs", {})
    if key not in cache:
        cache[key] = found.Hub(PROJECT, key[1])
    return cache[key]


def install_krx() -> None:
    """data.krx.co.kr 로 가는 모든 요청(pykrx 로그인 포함)을 hub 의 공용 관문으로. pykrx 를 import 하기 전에 부른다."""
    try:
        module()
        from market_data_hub import krx

        krx.install(PROJECT)
    except (RuntimeError, ImportError) as error:     # hub 가 없으면 --help 같은 명령은 돌게 두고 알린다
        print(f"[krx] 공용 관문을 설치하지 못했습니다(간격·차단 보호 없음): {error}", file=sys.stderr)


def kr_sources():
    """한국 자료를 어디서 받을지 정하는 hub 모듈 (저장된 것 → Yahoo → KRX Open API)."""
    module()
    from market_data_hub import kr as found

    return found


def openapi():
    module()
    from market_data_hub import krx_openapi as found

    return found


def suspects():
    """Yahoo 값이 의심될 때만 KRX Open API 와 대조하는 hub 모듈."""
    module()
    from market_data_hub import suspect as found

    return found


def rebase():
    """가격 기준이 바뀐 종목의 저장분을 다시 받아 바꾸는 hub 모듈."""
    module()
    from market_data_hub import rebase as found

    return found


def names():
    module()
    from market_data_hub import names as found

    return found


def yahoo():
    module()
    from market_data_hub import yahoo as found

    return found
