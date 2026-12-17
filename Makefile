.DEFAULT_GOAL := help

UV ?= uv
VENV ?= .venv
PYTHON ?= $(VENV)/bin/python
PORT ?= 7070
BENCHMARK_VENV ?= env/benchmarks
FEV_VENV ?= env/benchmark-fev
CHRONOS_VENV ?= env/chronos

.PHONY: help setup-env setup-timesfm setup-chronos setup-benchmarks download-models up logs down

ifneq ($(strip $(REQUESTS_CA_BUNDLE)),)
# uv uses SSL_CERT_FILE for a custom CA bundle.
setup-env setup-timesfm setup-chronos setup-benchmarks: export SSL_CERT_FILE ?= $(REQUESTS_CA_BUNDLE)
endif

help:
	@printf '%s\n' 'make setup-env  Create the Python 3.12 environment and install dependencies' \
		'make setup-timesfm  Install optional Google TimesFM dependencies' \
		'make setup-chronos  Install the optional Amazon Chronos environment' \
		'make setup-benchmarks  Install the optional public benchmark environment' \
		'make download-models  Cache all public model checkpoints and tokenizers' \
		'make up         Start the Forecast Anything WebUI in the background (installs TimesFM if needed)' \
		'make logs       Follow the WebUI log (Ctrl+C to stop following)' \
		'make down       Stop the WebUI started by make up' \
		'make help       Show these commands' \
		'' 'Default environment: .venv. Override with VENV or PYTHON.' 'Optional: make up PORT=7071'

setup-env:
	@command -v "$(UV)" >/dev/null 2>&1 || { printf '%s\n' 'Install uv first: https://docs.astral.sh/uv/getting-started/installation/' >&2; exit 1; }
	@if [ ! -f "$(VENV)/pyvenv.cfg" ]; then "$(UV)" venv --python 3.12 "$(VENV)"; fi
	@"$(VENV)/bin/python" -c 'import sys; sys.exit("Kronos needs Python 3.12. Set VENV to a new directory.") if sys.version_info[:2] != (3, 12) else None'
	@"$(UV)" pip install --python "$(VENV)/bin/python" -r requirements.txt -r webui/requirements.txt
	@printf '%s\n' 'Environment ready. Run make up.'

setup-timesfm: setup-env
	@"$(UV)" pip install --python "$(VENV)/bin/python" -r requirements.txt -r webui/requirements.txt -r webui/requirements-timesfm.txt

download-models:
	@if ! "$(PYTHON)" -c 'import huggingface_hub' >/dev/null 2>&1; then $(MAKE) setup-env; fi
	@"$(PYTHON)" -m webui.download_models

setup-chronos:
	@if [ ! -f "$(CHRONOS_VENV)/pyvenv.cfg" ]; then \
		if [ -x "$(PYTHON)" ]; then "$(UV)" venv --python "$(PYTHON)" "$(CHRONOS_VENV)"; \
		else "$(UV)" venv --python 3.12 "$(CHRONOS_VENV)"; fi; \
	fi
	@"$(UV)" pip install --python "$(CHRONOS_VENV)/bin/python" -r webui/requirements-chronos.txt

setup-benchmarks:
	@if [ ! -f "$(BENCHMARK_VENV)/pyvenv.cfg" ]; then \
		if [ -x "$(PYTHON)" ]; then "$(UV)" venv --python "$(PYTHON)" "$(BENCHMARK_VENV)"; \
		else "$(UV)" venv --python 3.12 "$(BENCHMARK_VENV)"; fi; \
	fi
	@"$(UV)" pip install --python "$(BENCHMARK_VENV)/bin/python" -r webui/requirements-benchmarks.txt
	@"$(UV)" pip install --python "$(BENCHMARK_VENV)/bin/python" --no-deps 'salesforce-gift-eval @ git+https://github.com/SalesforceAIResearch/gift-eval.git@de4e3e661b536b47ccb94090b72e76bb5c937b43'
	@"$(UV)" pip install --python "$(BENCHMARK_VENV)/bin/python" --no-deps \
		--build-constraints webui/timebench-build-constraints.txt \
		'timebench @ git+https://github.com/zqiao11/TIME.git@3192c8ef45003ae7e86298cc1fce51e797ac743b'
	@if [ ! -f "$(FEV_VENV)/pyvenv.cfg" ]; then "$(UV)" venv --python "$(BENCHMARK_VENV)/bin/python" "$(FEV_VENV)"; fi
	@"$(UV)" pip install --python "$(FEV_VENV)/bin/python" 'datasets==5.2.0' 'fev @ git+https://github.com/autogluon/fev.git@34611b2eca06541dd823888093f68e354ef1ced1'

up:
	@if ! "$(PYTHON)" -c "import timesfm3" 2>/dev/null; then \
		echo "🔧 Installing TimesFM dependencies (timesfm[torch]==3.0.2)..."; \
		command -v "$(UV)" >/dev/null 2>&1 || { printf '%s\n' 'Install uv first: https://docs.astral.sh/uv/getting-started/installation/' >&2; exit 1; }; \
		"$(UV)" pip install --python "$(PYTHON)" -r webui/requirements-timesfm.txt; \
	fi
	FORECAST_ANYTHING_TIMESFM=1 FORECAST_ANYTHING_TIMESFM_BACKEND=torch "$(PYTHON)" -m webui.manage up "$(PORT)"

logs:
	@"$(PYTHON)" -m webui.manage logs "$(PORT)"

down:
	@"$(PYTHON)" -m webui.manage down "$(PORT)"
