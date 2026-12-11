"""CPU-only regression check inside the Qwen NVIDIA test image."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import torch
from torch import nn

from vllm.models.qwen3_5.nvidia import mtp
from vllm.v1.worker.gpu.spec_decode.eagle import utils


def check():
    text = SimpleNamespace(vocab_size=16, hidden_size=4, num_hidden_layers=1,
                           mtp_num_hidden_layers=1, rms_norm_eps=1e-6,
                           tie_word_embeddings=False)
    cfg = SimpleNamespace(model_config=SimpleNamespace(hf_text_config=text), quant_config=None)
    group = SimpleNamespace(world_size=1, is_last_rank=True)
    with ExitStack() as patches:
        for module in (mtp, utils):
            patches.enter_context(patch.object(module, "get_pp_group", return_value=group))
        # Only unrelated network layers are stubs. Run both real MTP constructors,
        # the weight filter and the same sharing functions as the GPU model runner.
        for name in ("Qwen3_5DecoderLayer", "ColumnParallelLinear", "Qwen3_5RMSNorm"):
            patches.enter_context(patch.object(mtp, name, side_effect=lambda *a, **kw: nn.Identity()))
        patches.enter_context(patch.object(mtp, "LogitsProcessor", return_value=lambda head, x: head(x)))
        embedding_factory = patches.enter_context(patch.object(mtp, "VocabParallelEmbedding", side_effect=nn.Embedding))
        head_factory = patches.enter_context(patch.object(mtp, "ParallelLMHead", side_effect=lambda n,h,**kw: nn.Linear(h,n,bias=False)))
        draft = mtp.Qwen3_5MTP(vllm_config=cfg)
        embedding_factory.assert_not_called()
        head_factory.assert_not_called()
        assert draft.model.embed_tokens is None and draft.lm_head is None
        assert draft.is_unused_checkpoint_weight("model.language_model.embed_tokens.weight")
        assert draft.is_unused_checkpoint_weight("lm_head.weight")
        assert not draft.is_unused_checkpoint_weight("mtp.fc.weight")

        target = nn.Module()
        target.embed_tokens = nn.Embedding(text.vocab_size, text.hidden_size)
        head = nn.Linear(text.hidden_size, text.vocab_size, bias=False)
        utils.maybe_share_target_embed(draft, draft.model, target)
        assert utils.share_target_lm_head(draft, head, None) is head
        assert draft.model.embed_tokens is target.embed_tokens and draft.lm_head is head
        ids = torch.tensor([1, 2])
        x = draft.model.embed_input_ids(ids)
        torch.testing.assert_close(draft.compute_logits(x), head(target.embed_tokens(ids)))

        group.world_size = 2
        other = mtp.Qwen3_5MTP(vllm_config=cfg)
        embedding_factory.assert_called_once()
        head_factory.assert_called_once()
        assert not other.is_unused_checkpoint_weight("lm_head.weight")
        assert not other.is_unused_checkpoint_weight("model.language_model.embed_tokens.weight")
    print("PASS: PP=1 skips both allocations, reuses target objects and produces matching logits; PP>1 retains both constructors.")


if __name__ == "__main__":
    check()
