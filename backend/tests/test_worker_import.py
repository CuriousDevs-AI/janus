import subprocess
import sys


def test_the_worker_module_loads_on_its_own() -> None:
    # The worker starts as its own process, without the app loaded first, so an import loop that
    # pytest hides (it loads the app before any test) would stop every background job.
    ran = subprocess.run(
        [sys.executable, "-c", "import janus_api.worker.main"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert ran.returncode == 0, ran.stderr[-2000:]
