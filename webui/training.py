"""Fine-tune a Kronos predictor while retaining its published tokenizer."""

import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from .market_data import NY, PRICE_COLUMNS, ResearchError


def training_arrays(frame):
    from model.kronos import calc_time_stamps

    values = frame[PRICE_COLUMNS + ["volume"]].copy()
    values["amount"] = values["volume"] * values[PRICE_COLUMNS].mean(axis=1)
    timestamps = calc_time_stamps(pd.Series(frame.index.tz_convert(NY)))
    return values.to_numpy(dtype=np.float32), timestamps.to_numpy(dtype=np.float32)


def train_predictor(query, base, train, validation, destination, progress):
    import torch
    from model import Kronos, KronosPredictor, KronosTokenizer

    size = query.lookback + query.horizon + 1
    if min(len(train), len(validation)) < size:
        raise ResearchError(f"Training and validation each need at least {size} bars.")
    progress("Loading base checkpoint")
    # Forecasting uses the same single worker, so its model stays isolated from training.
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.manual_seed(query.seed)
    rng = np.random.default_rng(query.seed)
    tokenizer = KronosTokenizer.from_pretrained(base["tokenizer_id"], revision=base["tokenizer_revision"]).to(device).eval()
    model = Kronos.from_pretrained(base["model_id"], revision=base["model_revision"]).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=query.learning_rate)
    train_arrays = training_arrays(train)
    val_arrays = training_arrays(validation)

    def run_epoch(arrays, indices, training, epoch):
        model.train(training)
        values, stamps = arrays
        total_loss = 0.0
        for offset in range(0, len(indices), query.batch_size):
            if offset % (query.batch_size * 8) == 0:
                stage = "Training" if training else "Validating"
                progress(f"{stage} epoch {epoch}/{query.epochs} · {offset}/{len(indices)} windows",
                         epoch - 1, query.epochs)
            batch_indices = indices[offset:offset + query.batch_size, None] + np.arange(size)
            batch = values[batch_indices]
            context = batch[:, :query.lookback]
            mean = context.mean(axis=1, keepdims=True)
            deviation = context.std(axis=1, keepdims=True)
            batch = np.clip((batch - mean) / (deviation + 1e-5), -5, 5)
            x = torch.from_numpy(batch).to(device)
            stamp = torch.from_numpy(stamps[batch_indices, :][:, :-1, :]).to(device)
            with torch.no_grad():
                first, second = tokenizer.encode(x, half=True)
            with torch.set_grad_enabled(training):
                logits = model(first[:, :-1], second[:, :-1], stamp, use_teacher_forcing=True,
                               s1_targets=first[:, 1:])
                loss, _, _ = model.head.compute_loss(*logits, first[:, 1:], second[:, 1:])
                if training:
                    optimizer.zero_grad(set_to_none=True)
                    loss.backward()
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 3.0)
                    optimizer.step()
            loss_value = loss.item()
            if not math.isfinite(loss_value):
                raise ResearchError("Training loss is non-finite. Try a lower learning rate.")
            total_loss += loss_value * len(batch_indices)
        return total_loss / len(indices)

    destination.parent.mkdir(parents=True, exist_ok=True)
    losses = []
    best = math.inf
    with TemporaryDirectory(dir=destination.parent) as folder:
        checkpoint = Path(folder) / "checkpoint"
        for epoch in range(1, query.epochs + 1):
            train_starts = rng.permutation(len(train) - size + 1)
            val_starts = np.arange(len(validation) - size + 1)
            train_loss = run_epoch(train_arrays, train_starts, True, epoch)
            val_loss = run_epoch(val_arrays, val_starts, False, epoch)
            losses.append({"epoch": epoch, "train": train_loss, "validation": val_loss})
            if val_loss < best:
                best = val_loss
                model.save_pretrained(checkpoint)
            progress(f"Completed epoch {epoch}/{query.epochs}", epoch, query.epochs, {"losses": losses})
        progress("Verifying saved checkpoint")
        reloaded = Kronos.from_pretrained(str(checkpoint)).eval()
        predictor = KronosPredictor(reloaded, tokenizer, device=str(device), max_context=base["context_length"])
        sample = validation.iloc[:query.lookback + 1]
        output = predictor.predict(sample.iloc[:-1], pd.Series(sample.index[:-1].tz_convert(NY)),
                                   pd.Series(sample.index[-1:].tz_convert(NY)), pred_len=1,
                                   top_k=1, sample_count=1, verbose=False)
        if not np.isfinite(output.close.to_numpy()).all():
            raise ResearchError("The saved checkpoint failed its forecast check.")
        checkpoint.rename(destination)
    return losses, str(device)
