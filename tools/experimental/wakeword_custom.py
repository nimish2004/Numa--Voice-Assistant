"""
tools/experimental/wakeword_custom.py - Load and use custom trained wakeword models.

Experimental prototype (not wired into the active runtime).
Custom models are trained using tools/train_wakeword.py and stored as:
  assets/models/{wakeword}_classifier.pkl
  assets/models/{wakeword}_scaler.pkl

Falls back to openwakeword built-in models if custom models not found.
"""

import logging
import os
from pathlib import Path

import joblib
import numpy as np

logger = logging.getLogger(__name__)


class CustomWakewordModel:
    """Wrapper for custom trained wakeword classifier."""

    def __init__(self, wakeword: str, model_dir: Path = None):
        """Load custom trained classifier and scaler."""
        if model_dir is None:
            model_dir = Path(__file__).resolve().parents[2] / "assets" / "models"

        self.wakeword = wakeword
        self.clf_path = model_dir / f"{wakeword}_classifier.pkl"
        self.scaler_path = model_dir / f"{wakeword}_scaler.pkl"

        self.clf = None
        self.scaler = None
        self.embedding_model = None

        self._load()

    def _load(self):
        """Load classifier and scaler from disk."""
        if not self.clf_path.exists() or not self.scaler_path.exists():
            raise FileNotFoundError(
                f"Custom wakeword model for '{self.wakeword}' not found. "
                f"Expected: {self.clf_path} and {self.scaler_path}"
            )

        try:
            self.clf = joblib.load(self.clf_path)
            self.scaler = joblib.load(self.scaler_path)
            logger.info(f"Loaded custom wakeword model: {self.wakeword}")

            try:
                from openwakeword.model import Model
                self.embedding_model = Model(
                    wakeword_models=["embedding_model"],
                    inference_framework="onnx",
                )
            except Exception as e:
                logger.warning(f"Could not load openwakeword embeddings: {e}")

        except Exception as e:
            logger.error(f"Failed to load custom model: {e}")
            raise

    def _extract_embeddings(self, audio: np.ndarray) -> np.ndarray:
        """Extract embeddings using openwakeword."""
        if self.embedding_model is None:
            # Fallback to simple MFCC if openwakeword not available
            return self._extract_mfcc(audio)

        try:
            output = self.embedding_model.predict(audio.astype(np.float32))
            embeddings = output.get("embedding_model", None)
            if embeddings is not None and len(embeddings) > 0:
                return (
                    embeddings[0]
                    if isinstance(embeddings, list)
                    else embeddings
                )
        except Exception as e:
            logger.warning(f"Embedding extraction failed: {e}")

        return self._extract_mfcc(audio)

    def _extract_mfcc(self, audio: np.ndarray) -> np.ndarray:
        """Fallback: extract MFCC features."""
        try:
            import librosa

            mfccs = librosa.feature.mfcc(
                y=audio.astype(float), sr=16000, n_mfcc=13
            )
            return np.mean(mfccs, axis=1)
        except ImportError:
            # Fallback: simple spectral centroid
            magnitude = np.abs(np.fft.rfft(audio))
            freqs = np.fft.rfftfreq(len(audio), 1 / 16000)
            return np.array([np.mean(freqs * magnitude) / np.mean(magnitude)])

    def predict(self, audio: np.ndarray) -> dict:
        """
        Predict wakeword confidence.
        Returns dict matching openwakeword format: {wakeword: score}
        """
        if self.clf is None or self.scaler is None:
            return {self.wakeword: 0.0}

        try:
            embeddings = self._extract_embeddings(audio)
            embeddings_scaled = self.scaler.transform([embeddings])
            prob = self.clf.predict_proba(embeddings_scaled)[0][1]
            return {self.wakeword: float(prob)}
        except Exception as e:
            logger.warning(f"Prediction failed: {e}")
            return {self.wakeword: 0.0}


def get_wakeword_model(wakeword: str):
    """
    Get wakeword model (custom if available, otherwise openwakeword built-in).
    """
    model_dir = Path(__file__).resolve().parents[2] / "assets" / "models"

    custom_clf_path = model_dir / f"{wakeword}_classifier.pkl"
    custom_scaler_path = model_dir / f"{wakeword}_scaler.pkl"

    if custom_clf_path.exists() and custom_scaler_path.exists():
        logger.info(f"Loading custom wakeword model: {wakeword}")
        return CustomWakewordModel(wakeword, model_dir)

    logger.info(f"Using openwakeword built-in model: {wakeword}")
    from openwakeword.model import Model

    return Model(
        wakeword_models=[wakeword],
        inference_framework="onnx",
    )
