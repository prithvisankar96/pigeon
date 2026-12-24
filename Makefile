PY ?= .venv/bin/python
# The browser runs headed. A Linux server without a screen needs a virtual one; Mac and desktop Linux do not.
XVFB := $(if $(filter Linux,$(shell uname -s)),$(if $(DISPLAY),,xvfb-run -a))
SCENARIO ?= flipkart_leads
DAYS ?= 3
FAST ?= 1

.PHONY: install migrate seed worker dashboard simulate clear-sim check trial suggest report evidence accept test

install:            ## create .venv and install everything
	python3 -m venv .venv
	$(PY) -m pip install -r requirements.txt
	$(PY) -m playwright install chromium

migrate:            ## create or update the tables
	$(PY) -m alembic upgrade head

seed: migrate       ## load config/ into the database
	$(PY) -m app.cli seed

worker:             ## make worker [PLATFORMS="flipkart zepto"]
	$(XVFB) $(PY) -m app.cli worker $(if $(PLATFORMS),--platforms $(PLATFORMS))

dashboard:
	$(PY) -m streamlit run dashboard/app.py

simulate:           ## make simulate SCENARIO=all DAYS=3 [FAST=0] [SLACK=1]
	$(PY) -m sim.simulate $(SCENARIO) --days $(DAYS) $(if $(filter 1,$(FAST)),--fast) $(if $(SLACK),--slack)

clear-sim:          ## delete all simulated data
	$(PY) -m sim.simulate all --clear

check:              ## one live check per platform [PLATFORMS=...] [SKU=...]
	$(XVFB) $(PY) -m app.cli check $(if $(PLATFORMS),--platforms $(PLATFORMS)) $(if $(SKU),--sku $(SKU)) --screenshots

trial:              ## make trial PLATFORM=amazon, or PLATFORM=blinkit URL=https://blinkit.com/prn/.../prid/123
	$(XVFB) $(PY) -m app.cli trial $(PLATFORM) $(if $(URL),--url "$(URL)") $(if $(ROUNDS),--rounds $(ROUNDS)) $(if $(PINCODES),--pincodes $(PINCODES)) $(if $(DIRECT),--direct)

suggest:            ## make suggest NAME="pigeon mini chopper"
	$(XVFB) $(PY) -m app.cli suggest "$(NAME)"

report:             ## last week's report [WEEK_OF=2026-12-14] [SIM=1]
	$(PY) -m app.cli report $(if $(WEEK_OF),--week-of $(WEEK_OF)) $(if $(SIM),--simulated)

evidence:           ## make evidence EPISODE=3
	$(PY) -m app.cli evidence $(EPISODE)

accept:             ## make accept OBS=123
	$(PY) -m app.cli accept $(OBS)

test:
	$(PY) -m pytest -q -n 4
