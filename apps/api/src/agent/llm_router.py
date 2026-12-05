from litellm import Router
from src.config import get_settings
import logging

logger = logging.getLogger(__name__)

_router = None

def get_llm_router() -> Router:
    global _router
    if _router is not None:
        return _router
        
    settings = get_settings()
    
    all_possible_models = []
    
    # 1. Groq (Primary for ultrafast low-latency inference)
    if settings.GROQ_API_KEY and settings.GROQ_API_KEY.strip():
        all_possible_models.append({
            "model_name": "groq-llama3-70b",
            "litellm_params": {
                "model": "groq/openai/gpt-oss-120b",
                "api_key": settings.GROQ_API_KEY.strip(),
            },
            "tpm": 6000,
            "rpm": 30,
        })
        all_possible_models.append({
            "model_name": "groq-gpt-oss-20b",
            "litellm_params": {
                "model": "groq/openai/gpt-oss-20b",
                "api_key": settings.GROQ_API_KEY.strip(),
            },
            "tpm": 6000,
            "rpm": 30,
        })
        all_possible_models.append({
            "model_name": "groq-qwen-vision",
            "litellm_params": {
                "model": "groq/qwen/qwen3.8-27b",
                "api_key": settings.GROQ_API_KEY.strip(),
            },
            "tpm": 6000,
            "rpm": 15,
        })
        
    # 2. Gemini (Immediate high-capacity fallback with 1M TPM and large context)
    if settings.GEMINI_API_KEY and settings.GEMINI_API_KEY.strip():
        all_possible_models.append({
            "model_name": "gemini-flash",
            "litellm_params": {
                "model": "gemini/gemini-2.5-flash",
                "api_key": settings.GEMINI_API_KEY.strip(),
            },
            "tpm": 1000 * 1000,
            "rpm": 15,
        })

    # 3. Cerebras (Optional fast LPU provider, only if enabled)
    if settings.CEREBRAS_API_KEY and settings.CEREBRAS_API_KEY.strip():
        all_possible_models.append({
            "model_name": "cerebras-gpt-oss-120b",
            "litellm_params": {
                "model": "openai/gpt-oss-120b",
                "api_base": "https://api.cerebras.ai/v1",
                "api_key": settings.CEREBRAS_API_KEY.strip(),
            },
            "tpm": 30 * 1000,
            "rpm": 30,
        })
        
    # 4. GitHub Models (GPT-4o-mini, 150 RPD free)
    if settings.GITHUB_TOKEN and settings.GITHUB_TOKEN.strip():
        all_possible_models.append({
            "model_name": "github-gpt4o-mini",
            "litellm_params": {
                "model": "openai/gpt-4o-mini",
                "api_base": "https://models.inference.ai.azure.com",
                "api_key": settings.GITHUB_TOKEN.strip(),
            },
            "rpm": 15,
        })

    # 5. OpenRouter (Free tier model)
    if settings.OPENROUTER_API_KEY and settings.OPENROUTER_API_KEY.strip():
        all_possible_models.append({
            "model_name": "openrouter-free",
            "litellm_params": {
                "model": "openrouter/nvidia/nemotron-3.5-lightning:free",
                "api_key": settings.OPENROUTER_API_KEY.strip(),
            },
            "rpm": 20,
        })

    # 6. Ollama Local (only if explicitly enabled via OLLAMA_ENABLED=true in .env)
    if settings.OLLAMA_BASE_URL and settings.OLLAMA_BASE_URL != "http://localhost:11434":
        all_possible_models.append({
            "model_name": "ollama-local",
            "litellm_params": {
                "model": "ollama/llama3",
                "api_base": settings.OLLAMA_BASE_URL,
            },
        })

    if not all_possible_models:
        logger.warning("No LLM API keys provided in environment! Defaulting to groq placeholder.")
        all_possible_models.append({
            "model_name": "groq-llama3-70b",
            "litellm_params": {
                "model": "groq/llama-3.3-70b-versatile",
                "api_key": settings.GROQ_API_KEY.strip(),
            },
        })

    # Generate fallback list dynamically from available models
    available_model_names = [m["model_name"] for m in all_possible_models]
    fallbacks = []
    for i, name in enumerate(available_model_names):
        if name == "groq-qwen-vision":
            vision_fb = [m for m in ["gemini-flash", "github-gpt4o-mini", "openrouter-free"] if m in available_model_names and m != name]
            if vision_fb:
                fallbacks.append({name: vision_fb})
        else:
            # Exclude vision-specific model from standard text model fallbacks
            text_fallbacks = [m for m in available_model_names[i+1:] if m != "groq-qwen-vision"]
            if text_fallbacks:
                fallbacks.append({name: text_fallbacks})

    _router = Router(
        model_list=all_possible_models,
        fallbacks=fallbacks,
        num_retries=1,
        timeout=20.0,
        retry_after=0,
    )
    return _router

async def chat_completion(messages: list, tools: list = None, prefer_high_capacity: bool = False, **kwargs):
    router = get_llm_router()
    available_names = [m["model_name"] for m in router.model_list]
    primary_model_name = available_names[0] if available_names else "groq-llama3-70b"

    # Check if there is vision content
    is_vision = False
    for msg in messages:
        if isinstance(msg.get("content"), list):
            for item in msg["content"]:
                if item.get("type") == "image_url":
                    is_vision = True
                    break

    if is_vision:
        vision_capable = {"gemini-flash", "github-gpt4o-mini", "groq-qwen-vision", "openrouter-free"}
        target_model = next(
            (m["model_name"] for m in router.model_list if m["model_name"] in vision_capable),
            "groq-qwen-vision"
        )
    elif prefer_high_capacity and "gemini-flash" in available_names:
        # Use 1M TPM Gemini Flash for large synthesis/summarization to avoid 6k TPM rate limits
        target_model = "gemini-flash"
    else:
        target_model = primary_model_name

    params = {
        "model": target_model,
        "messages": messages,
        **kwargs
    }
    if tools:
        params["tools"] = tools
        
    return await router.acompletion(**params)
