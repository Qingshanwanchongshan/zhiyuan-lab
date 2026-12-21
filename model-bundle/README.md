# OneThinker-8B deployment weights

Source: https://huggingface.co/OneThink/OneThinker-8B (verify original model attribution in MODEL_CARD.md).
These files are local F16 projector and Q4_K_M language-model exports. They are full model weights, not a V2/I1 adapter.

Install Git LFS, run `git lfs pull`, then `python model-bundle/assemble.py`.
Select the assembled GGUF and projector in the project launcher. A compatible llama-server runtime is still required.
Parts plus assembled files require approximately 12.4 GB disk space. LFS download depends on the repository owner's quota.
