"""本机 GGUF 流式推理适配器。"""

from pathlib import Path


class LlamaCppBackend:
    def __init__(self, model_path, context=4096, threads=None):
        if not Path(model_path).is_file():
            raise FileNotFoundError(model_path)
        from llama_cpp import Llama

        settings = {"n_threads": threads} if threads is not None else {}
        self.model = Llama(model_path=str(model_path), n_ctx=context, verbose=False, **settings)

    def count_tokens(self, text):
        return len(self.model.tokenize(text.encode("utf-8"), add_bos=False))

    def chat(self, messages, temperature=0.2, max_tokens=512):
        chunks = self.model.create_chat_completion(
            messages=list(messages), temperature=temperature, max_tokens=max_tokens, stream=True,
        )
        try:
            for chunk in chunks:
                text = chunk["choices"][0]["delta"].get("content")
                if text:
                    yield text
        finally:
            chunks.close()
