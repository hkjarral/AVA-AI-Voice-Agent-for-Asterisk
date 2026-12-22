"""
Ollama API endpoints for Admin UI.

Provides endpoints to:
- Test connection to Ollama instance
- List available models
- Check model tool calling capabilities
"""
from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional, List
import httpx
from services.admin_destinations import ollama_tags, ProviderValidationError
import asyncio

router = APIRouter(prefix="/api/ollama", tags=["ollama"])

# Models known to support tool calling
TOOL_CAPABLE_MODELS = {
    "llama3.2", "llama3.1", "llama3", "llama3.2:1b", "llama3.2:3b",
    "mistral", "mistral-nemo", "mistral:7b",
    "qwen2.5", "qwen2.5:7b", "qwen2.5:14b", "qwen2",
    "command-r", "command-r-plus",
    "nemotron", "granite3-dense",
}


class OllamaTestRequest(BaseModel):
    base_url: str = "http://localhost:11434"


class OllamaModel(BaseModel):
    name: str
    size: int = 0
    modified_at: str = ""
    tools_capable: bool = False


class OllamaTestResponse(BaseModel):
    success: bool
    message: str
    models: List[OllamaModel] = []
    configured_model: Optional[str] = None
    hint: Optional[str] = None


class OllamaModelsResponse(BaseModel):
    success: bool
    models: List[OllamaModel] = []
    error: Optional[str] = None


def _model_supports_tools(model_name: str) -> bool:
    """Check if model is known to support tool calling."""
    model_base = model_name.split(":")[0].lower()
    return model_base in TOOL_CAPABLE_MODELS


@router.post("/test", response_model=OllamaTestResponse)
async def test_ollama_connection(request: OllamaTestRequest):
    """
    Test connection to an Ollama instance.
    
    Returns list of available models and their tool calling capabilities.
    """
    result = await list_ollama_models(request.base_url)
    if result.success:
        return OllamaTestResponse(success=True, message=f"Connected! Found {len(result.models)} models.", models=result.models)
    return OllamaTestResponse(success=False, message=result.error or "Cannot connect to Ollama")


@router.get("/models", response_model=OllamaModelsResponse)
async def list_ollama_models(base_url: str = "http://localhost:11434"):
    """List models from a validated Ollama service without following redirects."""
    try:
        status, raw = await ollama_tags(base_url)
        if status != 200:
            return OllamaModelsResponse(success=False, error=f"Ollama returned status {status}")
        models = [
            OllamaModel(name=m.get("name", ""), size=m.get("size", 0),
                        modified_at=m.get("modified_at", ""), tools_capable=_model_supports_tools(m.get("name", "")))
            for m in raw
        ]
        return OllamaModelsResponse(success=True, models=models)
    except ProviderValidationError:
        return OllamaModelsResponse(success=False, error="Check the service hostname, port and scheme. Public endpoints require verified HTTPS.")
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return OllamaModelsResponse(success=False, error="Connection timeout - is Ollama running?")
    except Exception:
        return OllamaModelsResponse(success=False, error="Cannot connect to Ollama. Check the URL and service.")


@router.get("/tool-capable-models")
async def get_tool_capable_models():
    """
    Get list of models known to support tool calling.
    
    This is a static list based on Ollama documentation.
    """
    return {
        "models": sorted(TOOL_CAPABLE_MODELS),
        "note": "These models support function/tool calling. Other models will work but without tool support.",
    }
