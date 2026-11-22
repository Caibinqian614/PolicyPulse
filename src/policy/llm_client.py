"""Non-streaming JSON client for a configured Chat Completions provider."""

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import requests
from dotenv import dotenv_values


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
TEMPERATURE = 0.1
MAX_TOKENS = 4096


class LLMError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    endpoint: str
    model: str
    api_key: str = field(repr=False)

    @classmethod
    def from_environment(cls) -> "LLMConfig":
        file_values = dotenv_values(ENV_FILE, encoding="utf-8-sig") if ENV_FILE.is_file() else {}
        keys = ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")
        values = {key: (os.environ.get(key) or file_values.get(key) or "").strip() for key in keys}
        missing = [key for key in keys if not values[key]]
        if missing:
            raise ValueError("实际模型调用缺少配置：" + "、".join(missing))
        base_url = values["LLM_BASE_URL"].rstrip("/")
        url = urlsplit(base_url)
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.hostname
            or (url.scheme != "https" and not (url.scheme == "http" and local))
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("LLM_BASE_URL 须为 HTTPS 接口基址，本机接口亦可使用 HTTP。")
        endpoint = base_url
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        return cls(values["LLM_PROVIDER"], endpoint, values["LLM_MODEL"], values["LLM_API_KEY"])


@dataclass(frozen=True)
class Completion:
    content: str
    request_id: str | None
    returned_model: str | None
    finish_reason: str | None
    usage: dict[str, int]
    elapsed_ms: int


class ChatCompletionsClient:
    def __init__(self, config: LLMConfig):
        self.config = config

    def complete(self, stage: str, messages: list[dict[str, str]]) -> Completion:
        payload = {
            "model": self.config.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "stream": False,
            "temperature": TEMPERATURE,
            "max_tokens": MAX_TOKENS,
        }
        if self.config.provider.casefold() == "deepseek":
            payload["thinking"] = {"type": "disabled"}

        start = time.monotonic()
        try:
            response = requests.post(
                self.config.endpoint,
                headers={"Authorization": f"Bearer {self.config.api_key}"},
                json=payload,
                timeout=(10, 60),
                allow_redirects=False,
            )
        except requests.exceptions.SSLError as error:
            raise LLMError("模型接口 TLS 校验失败。") from error
        except (requests.Timeout, requests.ConnectionError) as error:
            raise LLMError("连接模型接口失败或请求超时。", retryable=True) from error
        except requests.RequestException as error:
            raise LLMError("模型接口请求未能完成。") from error

        if response.status_code != 200:
            if response.status_code in (401, 403):
                raise LLMError(f"模型接口授权失败（HTTP {response.status_code}）。")
            retryable = response.status_code in (408, 429, 500, 502, 503, 504)
            raise LLMError(f"模型接口返回 HTTP {response.status_code}。", retryable=retryable)
        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"]["content"]
            if content is None:
                content = ""
            if not isinstance(content, str):
                raise TypeError("Invalid message content")
            returned_usage = data.get("usage") or {}
            if not isinstance(returned_usage, dict):
                raise TypeError("Invalid usage")
            usage = {
                key: value for key, value in returned_usage.items()
                if key in {"prompt_tokens", "completion_tokens", "total_tokens"}
                and type(value) is int and value >= 0
            }
            return Completion(
                content,
                data.get("id") or response.headers.get("x-request-id"),
                data.get("model"),
                choice.get("finish_reason"),
                usage,
                round((time.monotonic() - start) * 1000),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
            raise LLMError("模型返回不符合 Chat Completions 响应结构。", retryable=True) from error
