"""Quantized MiniLM encoder. Inference is entirely local. Download only via explicit setup."""
from pathlib import Path


class QuantizedEncoder:
    def __init__(self, directory):
        import onnxruntime as ort
        ort.disable_telemetry_events()
        from tokenizers import Tokenizer
        root = Path(directory)
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(root / "onnx/model_quantized.onnx"),
                                            sess_options=options, providers=["CPUExecutionProvider"])

    def encode(self, phrases):
        import numpy as np
        vectors = []
        for offset in range(0, len(phrases), 16):
            tokens = self.tokenizer.encode_batch(phrases[offset:offset + 16])
            ids = np.asarray([t.ids for t in tokens], dtype=np.int64)
            mask = np.asarray([t.attention_mask for t in tokens], dtype=np.int64)
            inputs = {"input_ids": ids, "attention_mask": mask,
                      "token_type_ids": np.zeros_like(ids)}
            hidden, = self.session.run(["last_hidden_state"], inputs)
            weights = mask[:, :, None].astype(np.float32)
            pooled = (hidden * weights).sum(axis=1) / weights.sum(axis=1).clip(min=1)
            vectors.append(pooled / np.linalg.norm(pooled, axis=1, keepdims=True).clip(min=1e-12))
        return np.vstack(vectors)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Download the public quantized MiniLM model for VEYL.")
    parser.add_argument("--download", action="store_true", required=True)
    parser.parse_args()
    from huggingface_hub import snapshot_download
    root = Path(__file__).resolve().parents[1] / ".veyl-models" / "all-MiniLM-L6-v2"
    snapshot_download("Xenova/all-MiniLM-L6-v2", local_dir=str(root), token=False,
                      allow_patterns=["tokenizer.json", "onnx/model_quantized.onnx"])
    encoder = QuantizedEncoder(root)
    if encoder.encode(["test"]).shape != (1, 384):
        raise RuntimeError("Unexpected MiniLM output shape.")
    print("MiniLM ready. Restart VEYL and type semantic status.")


if __name__ == "__main__":
    main()
