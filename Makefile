.PHONY: test verify-e2e clean-e2e

test:
	PYTHONPATH=services/ingestor pytest services/ingestor/tests
	PYTHONPATH=services/ts3-collector pytest services/ts3-collector/tests
	PYTHONPATH=services/system-collector pytest services/system-collector/tests

verify-e2e:
	./scripts/verify-e2e.sh

clean-e2e:
	docker compose -f docker-compose.test.yml down -v
