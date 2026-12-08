# Local-only inference

All model inference runs on this machine: faster-whisper for speech recognition and an Ollama-served local model for both LLM passes. Nothing — video, audio, transcript, or prompt — leaves the computer, including the UI, which bundles its fonts and makes no network requests. We accepted slower CPU inference and the quality ceiling of a small local model to keep the app usable on private recordings with no account, API key, or data-retention policy.

**Considered Options**: a hosted transcription/LLM API, which would be faster and higher quality but would send the recording off-machine; a hybrid that falls back to a cloud model when Ollama is absent, rejected because the privacy promise must hold unconditionally.
