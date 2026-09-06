import os

from dotenv import load_dotenv

load_dotenv()


def get_chat_llm(provider: str = "ollama", model_name: str = "qwen3:8b"):
    if provider == "ollama":
        from langchain_ollama import ChatOllama
        llm = ChatOllama(
            model=model_name,
            temperature=0,
            format="json",
            reasoning=False,
            num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "32768")),
            num_predict=int(os.getenv("OLLAMA_NUM_PREDICT", "8192")),
        )
    elif provider == "huggingface":
        from langchain_huggingface import HuggingFaceEndpoint, ChatHuggingFace
        llm_hf = HuggingFaceEndpoint(
            repo_id=model_name,
            task="text-generation",
            max_new_tokens=8192,
            do_sample=False,
        )
        llm = ChatHuggingFace(llm=llm_hf, verbose=True)
    elif provider == "openai":
        from langchain_openai import ChatOpenAI
        api_key = os.getenv("OPENAI_API_KEY")
        api_base = os.getenv("OPENAI_API_BASE")
        if api_key is None:
            print("Error: Please create a .env file in the working directory and set OPENAI_API_KEY.")
            exit()
        llm_kwargs = {"model": model_name, "api_key": api_key}
        if api_base:
            llm_kwargs["base_url"] = api_base
        llm = ChatOpenAI(**llm_kwargs)
    elif provider == "tongyi":
        # New multimodal Qwen models (including qwen3.7-flash) are not
        # supported by DashScope's legacy text-generation endpoint used by
        # ChatTongyi. Route them through DashScope's OpenAI-compatible API.
        from langchain_openai import ChatOpenAI

        api_key = os.getenv("DASHSCOPE_API_KEY")
        if not api_key:
            raise ValueError("DASHSCOPE_API_KEY is required for the tongyi provider.")
        llm = ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=os.getenv(
                "DASHSCOPE_API_BASE",
                "https://dashscope.aliyuncs.com/compatible-mode/v1",
            ),
            temperature=0,
            streaming=True,
        )
    else:
        raise ValueError(f"Unsupported provider: {provider}")
    return llm


def get_llm_model_name(llm) -> str:
    """Return the configured model name across LangChain chat providers."""
    return str(getattr(llm, "model_name", None) or getattr(llm, "model", "unknown"))


AVAILABLE_PROVIDERS = {
    "ollama": ["qwen3:8b"],
    "huggingface": ["Qwen/Qwen3-8B"],
    "openai": ["gpt-4-turbo", "o4-mini"],
    "tongyi": ["qwen3-8b", "qwen3-14b", "qwen3-32b", "qwen-turbo-2025-02-11"],
}

# Provider/model are configurable via env vars so alternative OpenAI-compatible
# endpoints (e.g. Moonshot/Kimi via OPENAI_API_BASE) can be used without editing code.
CODE_LLM_PROVIDER = os.getenv("CODE_LLM_PROVIDER", "tongyi")
CODE_LLM_MODEL = os.getenv("CODE_LLM_MODEL", "qwen3-8b")
JUDGE_LLM_PROVIDER = os.getenv("JUDGE_LLM_PROVIDER", "tongyi")
JUDGE_LLM_MODEL = os.getenv("JUDGE_LLM_MODEL", "qwen-flash")
code_llm = get_chat_llm(CODE_LLM_PROVIDER, CODE_LLM_MODEL)
judge_llm = get_chat_llm(JUDGE_LLM_PROVIDER, JUDGE_LLM_MODEL)
