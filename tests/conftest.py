import pytest

from secret_filter_eval.benchmark.generate import make_cases
from secret_filter_eval.safety import disable_telemetry


@pytest.fixture(scope="session", autouse=True)
def telemetry_off():
    disable_telemetry()


@pytest.fixture
def cases():
    return {case.case_id: case for case in make_cases()}
