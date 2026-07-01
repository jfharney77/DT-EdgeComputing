"""QLoRA fine-tuning for an edge asset adapter (spec 07, R3).

Trains a low-rank adapter on top of a 4-bit base model using the per-asset JSONL from
finetune.export_dataset, then exports GGUF for Ollama. One shared base; one small adapter
per asset (spec 07 R3/R6).

  python -m finetune.train_qlora --asset cnc_mill --base unsloth/llama-3.2-3b-instruct-bnb-4bit

Requires a CUDA GPU and `unsloth` + `trl` installed (NOT part of the stdlib-first core, and
not installed in the demo env) — this script is the reproducible recipe. After it writes the
GGUF adapter, serve it with the matching Modelfile:

  ollama create cnc_mill-triage -f finetune/Modelfile.mill
  # then point the edge config at it:  model: "cnc_mill-triage"   (spec 02, config-only)

Evaluate base vs. tuned on held-out data before promoting (finetune.evaluate, spec 07 R5/R6).
"""
from __future__ import annotations

import argparse
import json
import os


def _load_jsonl(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def main() -> int:
    ap = argparse.ArgumentParser(description="QLoRA fine-tune an edge asset adapter")
    ap.add_argument("--asset", required=True, help="e.g. cnc_mill")
    ap.add_argument("--base", default="unsloth/llama-3.2-3b-instruct-bnb-4bit")
    ap.add_argument("--data-dir", default="finetune/data")
    ap.add_argument("--out-dir", default="finetune/adapters")
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--max-seq", type=int, default=2048)
    ap.add_argument("--lr", type=float, default=2e-4)
    args = ap.parse_args()

    try:
        from unsloth import FastLanguageModel  # noqa: F401
        from trl import SFTTrainer
        from transformers import TrainingArguments
        from datasets import Dataset
    except ImportError:
        print("This recipe needs a CUDA GPU with `unsloth` + `trl` installed:\n"
              "  pip install 'unsloth[cu121] @ git+https://github.com/unslothai/unsloth.git' trl\n"
              "It is intentionally not part of the stdlib-first core. See finetune/README.md.")
        return 1

    train = _load_jsonl(f"{args.data_dir}/{args.asset}.train.jsonl")
    val = _load_jsonl(f"{args.data_dir}/{args.asset}.val.jsonl")
    print(f"asset={args.asset}  train={len(train)}  val={len(val)}  base={args.base}")

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.base, max_seq_length=args.max_seq, load_in_4bit=True)
    model = FastLanguageModel.get_peft_model(
        model, r=16, lora_alpha=16, lora_dropout=0.0, bias="none",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj",
                        "gate_proj", "up_proj", "down_proj"])

    def to_text(row):
        # Render our {messages:[...]} example with the model's chat template so training
        # matches how Ollama will format the same system+user prompt at inference.
        return {"text": tokenizer.apply_chat_template(row["messages"], tokenize=False)}

    ds = Dataset.from_list(train).map(to_text)
    val_ds = Dataset.from_list(val).map(to_text)

    trainer = SFTTrainer(
        model=model, tokenizer=tokenizer, train_dataset=ds, eval_dataset=val_ds,
        dataset_text_field="text", max_seq_length=args.max_seq,
        args=TrainingArguments(
            per_device_train_batch_size=2, gradient_accumulation_steps=4,
            warmup_steps=5, num_train_epochs=args.epochs, learning_rate=args.lr,
            logging_steps=10, optim="adamw_8bit", seed=42,
            output_dir=f"finetune/outputs/{args.asset}"),
    )
    trainer.train()

    os.makedirs(args.out_dir, exist_ok=True)
    # Export a Q4_K_M GGUF adapter for Ollama (spec 07 R3/R4).
    model.save_pretrained_gguf(f"{args.out_dir}/{args.asset}-triage", tokenizer,
                               quantization_method="q4_k_m")
    print(f"wrote adapter GGUF under {args.out_dir}/{args.asset}-triage")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
