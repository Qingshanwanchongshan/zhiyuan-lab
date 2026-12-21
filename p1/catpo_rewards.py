"""Cat-PO equations (2)-(7) and Qwen3-VL attention extraction."""
import math

import torch
from torch.nn.functional import cosine_similarity

ALPHA = 0.5
BASE_WEIGHT = 1.0


def visual_weights(attention, image_features, token_embeddings, *, chosen, alpha=ALPHA, base_weight=BASE_WEIGHT):
    if attention.ndim != 2 or image_features.ndim != 2 or token_embeddings.ndim != 2:
        raise ValueError("expected attention [tokens, patches] and two embedding matrices")
    if not all(attention.shape) or attention.shape != (len(token_embeddings), len(image_features)):
        raise ValueError("image patches or response tokens do not align")
    if not 0 <= alpha <= 1 or not math.isfinite(base_weight) or base_weight <= 0:
        raise ValueError("invalid reward parameters")
    attention = attention.float()
    if not torch.isfinite(attention).all() or (attention < 0).any():
        raise ValueError("attention must contain finite, nonnegative probabilities")
    global_score = attention.sum(dim=1)
    valid = global_score > 0
    distribution = attention / torch.where(valid, global_score, 1)[:, None]
    if attention.shape[1] > 1:
        entropy = -torch.special.xlogy(distribution, distribution).sum(dim=1)
        local = (1 - entropy / math.log(attention.shape[1])).clamp(0, 1)
        local = torch.where(valid, local, 0)
    else:
        local = torch.zeros_like(global_score)
    context = distribution @ image_features.float()
    semantic = cosine_similarity(token_embeddings.float(), context, dim=1)
    fused = alpha * (global_score + local) / 2 + (1 - alpha) * semantic
    mapped = fused.tanh()
    weights = base_weight + (mapped if chosen else 1 - mapped)
    weights = torch.where(valid, weights, base_weight)
    if not torch.isfinite(weights).all() or (weights < 0).any():
        raise ValueError("invalid computed reward")
    return weights


@torch.inference_mode()
def extract_pair(language, embedding, render_input, package, answers, image_token_id):
    """Score actual response positions on the last text layer, averaging its heads."""
    if language.training or "grid" not in package:
        raise ValueError("reward extraction requires evaluation mode and an image")
    attention_layer = language.layers[-1].self_attn
    config = attention_layer.config
    previous = config._attn_implementation
    prompt = package["prompt"]
    positions = [i for i, token in enumerate(prompt) if token == image_token_id]
    if len(positions) != len(package["features"]):
        raise ValueError("visual package and prompt image tokens do not align")
    result = {}
    for side, completion in zip(("chosen", "rejected"), answers, strict=True):
        tokens = completion[:-1]  # EOS has no visual semantics; append neutral weight below.
        if not tokens:
            raise ValueError("empty answer")
        captured = []

        def capture(_module, _inputs, output):
            weights = output[1]
            if weights is None:
                raise RuntimeError("eager attention did not return probabilities")
            captured.append(weights[0, :, len(prompt):, :][:, :, positions].float().mean(dim=0).cpu())

        config._attn_implementation = "eager"
        hook = attention_layer.register_forward_hook(capture)
        try:
            prepared = render_input(prompt + tokens, package)
            embeds = prepared["inputs_embeds"]
            prepared["attention_mask"] = torch.ones(embeds.shape[:2], device=embeds.device, dtype=torch.long)
            with torch.autocast(embeds.device.type, dtype=torch.bfloat16, enabled=embeds.is_cuda):
                language(use_cache=False, **prepared)
        finally:
            hook.remove()
            config._attn_implementation = previous
        if len(captured) != 1:
            raise RuntimeError("expected one attention capture per completion")
        weights = visual_weights(captured[0], package["features"], embedding[tokens].cpu(), chosen=side == "chosen")
        result[side] = [*weights.tolist(), 1.0]
    return result
