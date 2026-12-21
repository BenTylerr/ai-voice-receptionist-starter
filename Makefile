.PHONY: install run test docker

install:
	pip install -e ".[dev]"

run:
	PYTHONPATH=src uvicorn voice_router.api:app --reload --port 8000

test:
	PYTHONPATH=src pytest -v

docker:
	docker compose up --build
