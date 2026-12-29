PYTHON ?= .venv/bin/python
NODE ?= node

.PHONY: verify reproduce blind

# Offline software checks; no account, download, deployment, or billing action.
verify:
	$(PYTHON) -m pip check
	$(PYTHON) -m pytest -q
	$(NODE) --check watertrace/static/app.js
	$(NODE) --check watertrace/static/model.js
	$(NODE) --check watertrace/static/map.js
	$(NODE) --check watertrace/static/dashboard.js
	$(NODE) --check watertrace/static/flood-model.js
	$(NODE) --test --test-reporter=dot tests/watertrace.test.cjs
	$(PYTHON) scripts/check_watertrace_lab.py
	git diff --check

# Requires the already-downloaded test cache. Use a NEW output directory.
# mkdir deliberately fails if it exists; never replace prior evidence.
OUT ?= artifacts/reproduction
# The trained weights are not in Git; score v2 only where they are installed.
LEARNED := $(if $(wildcard watertrace/models/surface-water-unet-v2.onnx),--learned)
reproduce:
	$(PYTHON) scripts/verify_watertrace_data.py --split test
	mkdir "$(OUT)"
	$(PYTHON) scripts/evaluate_watertrace.py --split test --experiments $(LEARNED) --output "$(OUT)/evaluation.json"
	$(PYTHON) scripts/audit_watertrace_uncertainty.py "$(OUT)/evaluation.json" --output "$(OUT)/uncertainty.json"

# Event-disjoint check: Bolivia appears in no training, validation or test chip.
blind:
	$(PYTHON) scripts/verify_watertrace_data.py --split bolivia
	$(PYTHON) scripts/evaluate_watertrace.py --split bolivia $(LEARNED)
