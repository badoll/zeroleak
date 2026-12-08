SKILLS_DIR ?= $(HOME)/.agents/skills

.PHONY: setup setup-lite test doctor install-skill fixtures

setup:
	./scripts/install.sh

setup-lite:
	./scripts/install.sh --lite

test:
	uv run --no-sync pytest -v

doctor:
	uv run --no-sync zeroleak doctor

install-skill:
	mkdir -p "$(SKILLS_DIR)"
	ln -sfn "$(CURDIR)/.agents/skills/zeroleak" "$(SKILLS_DIR)/zeroleak"

fixtures:
	uv run --no-sync python tests/fixtures/generate_fixtures.py
