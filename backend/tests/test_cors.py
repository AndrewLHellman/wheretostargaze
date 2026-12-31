import pytest
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from pydantic import ValidationError

from config import DEFAULT_CORS_ALLOWED_ORIGINS, Settings
from main import CORS_ALLOW_HEADERS, CORS_ALLOW_METHODS


class TestCorsSettings:
    def test_default_cors_allowed_origins(self, monkeypatch):
        monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
        cfg = Settings(_env_file=None)
        assert cfg.cors_allowed_origins == DEFAULT_CORS_ALLOWED_ORIGINS
        assert "http://localhost:3000" in cfg.cors_allowed_origins
        assert "http://127.0.0.1:3000" in cfg.cors_allowed_origins

    def test_comma_separated_env_origins(self, monkeypatch):
        monkeypatch.setenv(
            "CORS_ALLOWED_ORIGINS",
            " https://wheretostargaze.us/ , https://www.wheretostargaze.us ",
        )
        cfg = Settings(_env_file=None)
        assert cfg.cors_allowed_origins == [
            "https://wheretostargaze.us",
            "https://www.wheretostargaze.us",
        ]

    def test_json_list_env_origins(self, monkeypatch):
        monkeypatch.setenv(
            "CORS_ALLOWED_ORIGINS",
            '["https://wheretostargaze.us", "http://localhost:3000/"]',
        )
        cfg = Settings(_env_file=None)
        assert cfg.cors_allowed_origins == [
            "https://wheretostargaze.us",
            "http://localhost:3000",
        ]

    def test_empty_env_origins_allows_none(self, monkeypatch):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "   ")
        cfg = Settings(_env_file=None)
        assert cfg.cors_allowed_origins == []

    @pytest.mark.parametrize(
        "bad_value",
        [
            "*",
            "http://localhost:3000,*",
            '["*"]',
            "https://*.wheretostargaze.us",
        ],
    )
    def test_wildcard_origins_rejected(self, monkeypatch, bad_value):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", bad_value)
        with pytest.raises(ValidationError, match="Wildcard"):
            Settings(_env_file=None)

    def test_invalid_scheme_rejected(self, monkeypatch):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "wheretostargaze.us")
        with pytest.raises(ValidationError, match="http://"):
            Settings(_env_file=None)


class TestCorsMiddlewareBehavior:
    @pytest.mark.parametrize(
        "origin",
        ["http://localhost:3000", "http://127.0.0.1:3000"],
    )
    def test_preflight_allowed_origin_post_custom_spot(self, client, origin):
        response = client.options(
            "/api/spots/custom",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.headers.get("access-control-allow-origin") == origin
        allow_methods = response.headers.get("access-control-allow-methods", "")
        assert "POST" in allow_methods
        assert "GET" in allow_methods
        assert "OPTIONS" in allow_methods
        assert "DELETE" not in allow_methods

    def test_preflight_allowed_origin_post_spots_and_get_astronomy(self, client):
        origin = "http://localhost:3000"

        spots_preflight = client.options(
            "/api/spots",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, Accept",
            },
        )
        assert spots_preflight.status_code == status.HTTP_200_OK
        assert spots_preflight.headers.get("access-control-allow-origin") == origin

        astro_preflight = client.options(
            "/api/astronomy",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Accept",
            },
        )
        assert astro_preflight.status_code == status.HTTP_200_OK
        assert astro_preflight.headers.get("access-control-allow-origin") == origin

    def test_preflight_untrusted_origin_rejected(self, client):
        response = client.options(
            "/api/spots/custom",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "access-control-allow-origin" not in response.headers

    def test_actual_request_untrusted_origin_has_no_allow_origin_header(self, client):
        response = client.get(
            "/health",
            headers={"Origin": "https://untrusted.example"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert "access-control-allow-origin" not in response.headers

    def test_actual_request_allowed_origin_sets_exact_allow_origin_header(self, client):
        origin = "http://localhost:3000"
        response = client.get(
            "/health",
            headers={"Origin": origin},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.headers.get("access-control-allow-origin") == origin

    def test_preflight_disallowed_method_delete_rejected(self, client):
        response = client.options(
            "/api/spots/custom",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "DELETE",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Disallowed CORS method" in response.text

    def test_preflight_allowed_origin_with_auth_headers(self, client):
        origin = "http://localhost:3000"
        response = client.options(
            "/api/spots/custom",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, Authorization, X-Custom-Spot-Token",
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.headers.get("access-control-allow-origin") == origin

    def test_preflight_disallowed_header_rejected(self, client):
        response = client.options(
            "/api/spots/custom",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "X-Untrusted-Header",
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Disallowed CORS headers" in response.text

    def test_custom_configured_origins_allow_only_configured_origin(self, monkeypatch):
        monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://wheretostargaze.us")
        custom_settings = Settings(_env_file=None)

        custom_app = FastAPI()
        custom_app.add_middleware(
            CORSMiddleware,
            allow_origins=custom_settings.cors_allowed_origins,
            allow_methods=CORS_ALLOW_METHODS,
            allow_headers=CORS_ALLOW_HEADERS,
        )

        @custom_app.post("/api/spots/custom")
        async def _dummy_custom_spot():
            return {"ok": True}

        custom_client = TestClient(custom_app)

        allowed = custom_client.options(
            "/api/spots/custom",
            headers={
                "Origin": "https://wheretostargaze.us",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert allowed.status_code == status.HTTP_200_OK
        assert allowed.headers.get("access-control-allow-origin") == "https://wheretostargaze.us"

        rejected = custom_client.options(
            "/api/spots/custom",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert rejected.status_code == status.HTTP_400_BAD_REQUEST
        assert "access-control-allow-origin" not in rejected.headers
