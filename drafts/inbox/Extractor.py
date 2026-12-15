#!/usr/bin/env python3
"""
music_extractor.py — Offline Python MIR Extractor for Uypocode Music@"1.0.0"

Extracts vectorized acoustic features (soundfile + librosa + NumPy/SciPy),
optional 4-stem profiles (Demucs), and optional time-aligned lyrics
(LRC / plain text / Whisper) into a Uypocode Audio_Analysis_Bundle.

Strictly offline batch processing: no real-time audio callbacks or sample-by-sample loops.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import librosa
import numpy as np
import soundfile as sf


# ---------------------------------------------------------------------------
# Uypocode Music@"1.0.0" Data Contracts (1:1 Schema Mirror)
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class AudioSource:
    Title: str
    Artist: str = "Unknown"
    File_Path: str = ""
    Format: str = "WAV"
    Sample_Rate: int = 44100
    Duration_Sec: float = 0.0
    Channels: int = 2


@dataclasses.dataclass
class FrameFeatures:
    Start_Sec: float
    End_Sec: float
    Tempo_BPM: float
    RMS_Energy: float
    Dynamic_Range: float
    Spectral_Centroid: float
    Spectral_Flux: float
    Spectral_Flatness: float
    Onset_Density: float
    Beat_Stability: float
    Mode_Valence_Hint: float
    Harmonic_Dissonance: float
    Percussive_Ratio: float
    Low_End_Weight: float


@dataclasses.dataclass
class StemProfile:
    Vocals_Energy: float
    Drums_Energy: float
    Bass_Energy: float
    Other_Energy: float
    Vocal_Roughness: float
    Vocal_Pitch_Var: float


@dataclasses.dataclass
class LyricSpan:
    Start_Sec: float
    End_Sec: float
    Text_Content: str
    Delivery_Tag: str = "Clean"
    Semantic_Valence: float = 0.0
    Semantic_Gravity: float = 0.5
    Agency_Stance: str = "Neutral"
    Annotated: bool = False


@dataclasses.dataclass
class AudioAnalysisBundle:
    Source: AudioSource
    Global_BPM: float
    Key_Estimate: str
    Windows: List[FrameFeatures]
    Stems: List[StemProfile]
    Lyrics: List[LyricSpan]
    Extractor_Note: str


# ---------------------------------------------------------------------------
# Psychoacoustic Constants (Krumhansl-Schmuckler & Pitch-Class Roughness)
# ---------------------------------------------------------------------------

PITCH_CLASSES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

# Krumhansl-Schmuckler key-finding profiles (C Major / C Minor)
KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)

def _build_dissonance_matrix() -> np.ndarray:
    """12x12 symmetric pitch-class interval dissonance weights (semitone, tritone, whole-tone)."""
    weights = np.zeros((12, 12), dtype=np.float64)
    interval_cost = {1: 1.00, 6: 0.85, 2: 0.50}
    for i in range(12):
        for j in range(12):
            dist = min(abs(i - j), 12 - abs(i - j))
            weights[i, j] = interval_cost.get(dist, 0.0)
    return weights

DISSONANCE_MATRIX = _build_dissonance_matrix()


def clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return float(max(lo, min(hi, val)))


def r3(val: float) -> float:
    return round(float(val), 3)


# ---------------------------------------------------------------------------
# Layer 1: Offline Audio Ingestion
# ---------------------------------------------------------------------------

def load_audio_offline(
    file_path: Path,
    target_sr: int = 22050,
    title: Optional[str] = None,
    artist: str = "Unknown",
) -> Tuple[np.ndarray, int, AudioSource]:
    """
    Read audio file offline via soundfile (with librosa fallback for MP3/M4A if needed).
    Returns mono float32 array at target_sr plus original AudioSource metadata.
    """
    if not file_path.exists():
        raise FileNotFoundError(f"Audio file not found: {file_path}")

    fmt = file_path.suffix.lstrip(".").upper() or "UNKNOWN"
    orig_sr = target_sr
    channels = 1
    duration_sec = 0.0

    try:
        info = sf.info(str(file_path))
        orig_sr = int(info.samplerate)
        channels = int(info.channels)
        duration_sec = float(info.duration)
        data, sr = sf.read(str(file_path), dtype="float32", always_2d=True)
        # Mix to mono via vectorized mean across channels
        y_mono = np.mean(data, axis=1, dtype=np.float32)
        if sr != target_sr:
            y_mono = librosa.resample(y_mono, orig_sr=sr, target_sr=target_sr)
    except Exception:
        # Fallback for codecs libsndfile cannot decode on older installs
        y_raw, sr = librosa.load(str(file_path), sr=None, mono=False)
        orig_sr = int(sr)
        if y_raw.ndim == 2:
            channels = int(y_raw.shape[0])
            y_mono = np.mean(y_raw, axis=0, dtype=np.float32)
        else:
            channels = 1
            y_mono = y_raw.astype(np.float32)
        duration_sec = float(len(y_mono) / max(1, orig_sr))
        if orig_sr != target_sr:
            y_mono = librosa.resample(y_mono, orig_sr=orig_sr, target_sr=target_sr)

    source = AudioSource(
        Title=title or file_path.stem,
        Artist=artist,
        File_Path=str(file_path),
        Format=fmt,
        Sample_Rate=orig_sr,
        Duration_Sec=round(duration_sec, 2),
        Channels=channels,
    )
    return y_mono, target_sr, source


# ---------------------------------------------------------------------------
# Layer 2: Vectorized MIR Extraction & Segmentation
# ---------------------------------------------------------------------------

def estimate_key_and_mode(chroma_mean: np.ndarray) -> Tuple[str, float]:
    """
    Correlate 12-bin mean chroma against all 24 Krumhansl-Schmuckler major/minor profiles.
    Returns (Key_Estimate, Mode_Valence_Hint in [-1.0, 1.0]).
    """
    if np.allclose(chroma_mean, 0.0) or np.std(chroma_mean) < 1e-8:
        return "Atonal_Or_Silent", 0.0

    c = chroma_mean - np.mean(chroma_mean)
    c_norm = np.linalg.norm(c)
    if c_norm < 1e-8:
        return "Atonal_Or_Silent", 0.0
    c_unit = c / c_norm

    maj_norm = (KS_MAJOR - np.mean(KS_MAJOR)) / np.linalg.norm(KS_MAJOR - np.mean(KS_MAJOR))
    min_norm = (KS_MINOR - np.mean(KS_MINOR)) / np.linalg.norm(KS_MINOR - np.mean(KS_MINOR))

    major_corrs = np.array([float(np.dot(c_unit, np.roll(maj_norm, k))) for k in range(12)])
    minor_corrs = np.array([float(np.dot(c_unit, np.roll(min_norm, k))) for k in range(12)])

    best_maj_idx = int(np.argmax(major_corrs))
    best_min_idx = int(np.argmax(minor_corrs))
    best_maj = float(major_corrs[best_maj_idx])
    best_min = float(minor_corrs[best_min_idx])

    if max(best_maj, best_min) < 0.22:
        key_label = "Atonal_Or_Ambiguous"
    elif best_maj >= best_min:
        key_label = f"{PITCH_CLASSES[best_maj_idx]}_Major"
    else:
        key_label = f"{PITCH_CLASSES[best_min_idx]}_Minor"

    # Typical major-minor correlation spread sits around [-0.35, +0.35]
    mode_hint = clamp((best_maj - best_min) * 2.5, -1.0, 1.0)
    return key_label, mode_hint


def compute_beat_stability(onset_slice: np.ndarray, sr: int, hop_length: int) -> float:
    """
    Estimate rhythmic groove lock [0.0, 1.0] via peak normalized autocorrelation
    of the onset envelope within the musical tempo range (55–190 BPM).
    """
    if len(onset_slice) < 16 or float(np.std(onset_slice)) < 1e-6:
        return 0.0

    oe = onset_slice - np.mean(onset_slice)
    ac = np.correlate(oe, oe, mode="full")[len(oe) - 1 :]
    if ac[0] <= 1e-9:
        return 0.0
    ac = ac / ac[0]

    fps = sr / hop_length
    lag_min = max(2, int(round(fps * 60.0 / 190.0)))
    lag_max = min(len(ac) - 1, int(round(fps * 60.0 / 55.0)))
    if lag_max <= lag_min:
        return 0.0

    peak_corr = float(np.max(ac[lag_min : lag_max + 1]))
    return clamp(peak_corr, 0.0, 1.0)


def build_window_boundaries(
    n_frames: int,
    sr: int,
    hop_length: int,
    mode: str,
    window_sec: float,
    num_sections: int,
    chroma: np.ndarray,
    mfcc: np.ndarray,
) -> List[Tuple[int, int]]:
    """
    Partition track frames into either fixed-duration windows or agglomerative
    musical sections (Intro / Verse / Chorus / Bridge / Outro proxy).
    """
    if mode == "auto" and n_frames > max(8, num_sections * 4):
        # Combine normalized chroma + MFCC for timbral & harmonic structure segmentation
        feat = np.vstack([
            librosa.util.normalize(chroma, axis=0),
            librosa.util.normalize(mfcc, axis=0),
        ])
        bounds = librosa.segment.agglomerative(feat, k=max(2, num_sections))
        frame_pts = sorted(set([0] + [int(b) for b in bounds if 0 < b < n_frames] + [n_frames]))
        return [(frame_pts[i], frame_pts[i + 1]) for i in range(len(frame_pts) - 1)]

    # Fixed-duration offline chunks
    step_frames = max(1, int(round(window_sec * sr / hop_length)))
    windows: List[Tuple[int, int]] = []
    start = 0
    while start < n_frames:
        end = min(n_frames, start + step_frames)
        # Merge tiny trailing sliver (< 25% of a window) into previous chunk
        if windows and (end - start) < (step_frames * 0.25):
            prev_s, _ = windows[-1]
            windows[-1] = (prev_s, end)
            break
        windows.append((start, end))
        start = end
    return windows


def extract_mir_features(
    y: np.ndarray,
    sr: int,
    segment_mode: str = "fixed",
    window_sec: float = 15.0,
    num_sections: int = 8,
    hop_length: int = 512,
    n_fft: int = 2048,
) -> Tuple[float, str, List[FrameFeatures], List[Tuple[float, float]]]:
    """
    Run vectorized STFT, HPSS, CQT chroma, onset, and tempo extraction once across
    the track, then aggregate into FrameFeatures windows.
    """
    # 1. Core spectral representations (computed once, vectorized)
    S_complex = librosa.stft(y, n_fft=n_fft, hop_length=hop_length)
    S_mag = np.abs(S_complex)
    S_pow = S_mag ** 2

    # Harmonic-Percussive Source Separation directly on magnitude spectrogram (fast)
    S_harm, S_perc = librosa.decompose.hpss(S_mag)
    harm_energy = np.sum(S_harm ** 2, axis=0)
    perc_energy = np.sum(S_perc ** 2, axis=0)
    perc_ratio_frames = perc_energy / (harm_energy + perc_energy + 1e-10)

    # Low-end weight: energy below 250 Hz relative to full spectrum
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    low_mask = freqs <= 250.0
    low_energy = np.sum(S_pow[low_mask, :], axis=0)
    tot_energy = np.sum(S_pow, axis=0) + 1e-10
    low_weight_frames = low_energy / tot_energy

    # Frame-level loudness, brightness, flatness, flux, chroma, MFCC
    rms_frames = librosa.feature.rms(S=S_mag, frame_length=n_fft, hop_length=hop_length)[0]
    centroid_frames = librosa.feature.spectral_centroid(S=S_mag, sr=sr)[0]
    flatness_frames = librosa.feature.spectral_flatness(S=S_mag)[0]
    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop_length)
    onset_frames = set(librosa.onset.onset_detect(onset_envelope=onset_env, sr=sr, hop_length=hop_length).tolist())
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop_length)
    mfcc = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=13, hop_length=hop_length)

    # Align frame counts across transforms
    n_frames = min(
        S_mag.shape[1],
        len(rms_frames),
        len(centroid_frames),
        len(flatness_frames),
        len(onset_env),
        chroma.shape[1],
        mfcc.shape[1],
    )
    rms_frames = rms_frames[:n_frames]
    centroid_frames = centroid_frames[:n_frames]
    flatness_frames = flatness_frames[:n_frames]
    onset_env = onset_env[:n_frames]
    perc_ratio_frames = perc_ratio_frames[:n_frames]
    low_weight_frames = low_weight_frames[:n_frames]
    chroma = chroma[:, :n_frames]
    mfcc = mfcc[:, :n_frames]

    # Global tempo and key
    tempo_raw, _ = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, hop_length=hop_length)
    global_bpm = float(np.atleast_1d(tempo_raw)[0])
    if global_bpm <= 0.0:
        global_bpm = 120.0
    global_key, _ = estimate_key_and_mode(np.mean(chroma, axis=1))

    # Vectorized per-frame harmonic dissonance: c^T W c
    chroma_l1 = chroma / (np.sum(chroma, axis=0, keepdims=True) + 1e-10)
    dissonance_frames = np.clip(np.sum(chroma_l1 * (DISSONANCE_MATRIX @ chroma_l1), axis=0) * 2.2, 0.0, 1.0)

    # Track-level reference scaling for RMS and onset flux
    rms_db = librosa.amplitude_to_db(rms_frames + 1e-10, ref=1.0)
    flux_p95 = max(1e-6, float(np.percentile(onset_env, 95)))

    # 2. Segment boundaries
    frame_windows = build_window_boundaries(
        n_frames=n_frames,
        sr=sr,
        hop_length=hop_length,
        mode=segment_mode,
        window_sec=window_sec,
        num_sections=num_sections,
        chroma=chroma,
        mfcc=mfcc,
    )

    windows_out: List[FrameFeatures] = []
    time_spans: List[Tuple[float, float]] = []

    for f0, f1 in frame_windows:
        t0 = float(librosa.frames_to_time(f0, sr=sr, hop_length=hop_length))
        t1 = float(librosa.frames_to_time(f1, sr=sr, hop_length=hop_length))
        dur = max(0.01, t1 - t0)
        time_spans.append((t0, t1))

        # Local tempo (fallback to global BPM on very short or ambient slices)
        oe_slice = onset_env[f0:f1]
        if len(oe_slice) >= 32 and float(np.std(oe_slice)) > 1e-4:
            loc_t, _ = librosa.beat.beat_track(onset_envelope=oe_slice, sr=sr, hop_length=hop_length)
            local_bpm = float(np.atleast_1d(loc_t)[0])
            if local_bpm < 40.0 or local_bpm > 240.0:
                local_bpm = global_bpm
        else:
            local_bpm = global_bpm

        # Loudness mapped smoothly from [-45 dBFS, -5 dBFS] -> [0.0, 1.0]
        db_slice = rms_db[f0:f1]
        rms_norm = clamp((float(np.mean(db_slice)) + 45.0) / 40.0, 0.0, 1.0)

        # Dynamic range: 95th - 10th percentile dB spread normalized against 28 dB ceiling
        dyn_db = float(np.percentile(db_slice, 95) - np.percentile(db_slice, 10))
        dyn_norm = clamp(dyn_db / 28.0, 0.0, 1.0)

        # Brightness: log-frequency centroid from 250 Hz (dark) to 6000 Hz (bright)
        mean_cent = max(50.0, float(np.mean(centroid_frames[f0:f1])))
        cent_norm = clamp(
            (math.log2(mean_cent) - math.log2(250.0)) / (math.log2(6000.0) - math.log2(250.0)),
            0.0,
            1.0,
        )

        # Spectral flux: mean onset strength normalized against track's 95th percentile
        flux_norm = clamp(float(np.mean(oe_slice)) / flux_p95, 0.0, 1.0)

        # Spectral flatness: power-scaled so clean vs. distorted/noisy textures separate clearly
        mean_flat = float(np.mean(flatness_frames[f0:f1]))
        flat_norm = clamp(mean_flat ** 0.35, 0.0, 1.0)

        # Onset density: attacks/sec normalized against 7.0 attacks/sec ceiling
        n_onsets = sum(1 for f in range(f0, f1) if f in onset_frames)
        onset_dens = clamp((n_onsets / dur) / 7.0, 0.0, 1.0)

        # Beat stability
        beat_stab = compute_beat_stability(oe_slice, sr=sr, hop_length=hop_length)

        # Mode proxy & harmonic dissonance
        _, mode_hint = estimate_key_and_mode(np.mean(chroma[:, f0:f1], axis=1))
        diss_norm = clamp(float(np.mean(dissonance_frames[f0:f1])), 0.0, 1.0)

        # HPSS & sub-250 Hz weight
        perc_norm = clamp(float(np.mean(perc_ratio_frames[f0:f1])), 0.0, 1.0)
        low_norm = clamp(float(np.mean(low_weight_frames[f0:f1])), 0.0, 1.0)

        windows_out.append(
            FrameFeatures(
                Start_Sec=round(t0, 2),
                End_Sec=round(t1, 2),
                Tempo_BPM=round(local_bpm, 1),
                RMS_Energy=r3(rms_norm),
                Dynamic_Range=r3(dyn_norm),
                Spectral_Centroid=r3(cent_norm),
                Spectral_Flux=r3(flux_norm),
                Spectral_Flatness=r3(flat_norm),
                Onset_Density=r3(onset_dens),
                Beat_Stability=r3(beat_stab),
                Mode_Valence_Hint=r3(mode_hint),
                Harmonic_Dissonance=r3(diss_norm),
                Percussive_Ratio=r3(perc_norm),
                Low_End_Weight=r3(low_norm),
            )
        )

    return round(global_bpm, 1), global_key, windows_out, time_spans


# ---------------------------------------------------------------------------
# Optional Tier 1: Neural 4-Stem Separation (Demucs)
# ---------------------------------------------------------------------------

def extract_stems_optional(
    file_path: Path,
    time_spans: List[Tuple[float, float]],
) -> Tuple[List[StemProfile], Optional[str]]:
    """
    Separate drums, bass, other, and vocals offline via Demucs htdemucs.
    Returns (Stems, Note_Or_Missing_Capability).
    """
    try:
        import torch
        from demucs.apply import apply_model
        from demucs.pretrained import get_model
    except ImportError:
        return [], "Missing_Capability(Demucs/PyTorch not installed; Stems omitted honestly)"

    model = get_model("htdemucs")
    model.eval()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model.to(device)

    stem_sr = int(model.samplerate)
    wav, _ = librosa.load(str(file_path), sr=stem_sr, mono=False)
    if wav.ndim == 1:
        wav = np.stack([wav, wav], axis=0)
    elif wav.shape[0] > 2:
        wav = wav[:2, :]

    wav_tensor = torch.from_numpy(wav).float().unsqueeze(0).to(device)
    with torch.no_grad():
        sources = apply_model(model, wav_tensor, shifts=1, split=True, overlap=0.25)[0].cpu().numpy()

    # Map Demucs source order (typically ["drums", "bass", "other", "vocals"])
    src_map = {name: np.mean(sources[idx], axis=0) for idx, name in enumerate(model.sources)}
    vocals = src_map.get("vocals", np.zeros(wav.shape[1], dtype=np.float32))
    drums = src_map.get("drums", np.zeros(wav.shape[1], dtype=np.float32))
    bass = src_map.get("bass", np.zeros(wav.shape[1], dtype=np.float32))
    other = src_map.get("other", np.zeros(wav.shape[1], dtype=np.float32))

    # Precompute isolated vocal roughness and f0 pitch contour once
    voc_S = np.abs(librosa.stft(vocals, n_fft=2048, hop_length=512))
    voc_flat = librosa.feature.spectral_flatness(S=voc_S)[0]
    f0, voiced_flag, _ = librosa.pyin(
        vocals,
        fmin=float(librosa.note_to_hz("C2")),
        fmax=float(librosa.note_to_hz("C6")),
        sr=stem_sr,
        hop_length=512,
    )

    stems_out: List[StemProfile] = []
    for t0, t1 in time_spans:
        s0 = max(0, int(round(t0 * stem_sr)))
        s1 = min(len(vocals), int(round(t1 * stem_sr)))
        if s1 <= s0:
            stems_out.append(StemProfile(0.0, 0.0, 0.0, 0.0, 0.0, 0.0))
            continue

        e_v = float(np.sqrt(np.mean(vocals[s0:s1] ** 2)))
        e_d = float(np.sqrt(np.mean(drums[s0:s1] ** 2)))
        e_b = float(np.sqrt(np.mean(bass[s0:s1] ** 2)))
        e_o = float(np.sqrt(np.mean(other[s0:s1] ** 2)))
        total = e_v + e_d + e_b + e_o + 1e-10

        fr0 = max(0, int(librosa.time_to_frames(t0, sr=stem_sr, hop_length=512)))
        fr1 = min(len(voc_flat), int(librosa.time_to_frames(t1, sr=stem_sr, hop_length=512)))

        if fr1 > fr0:
            v_rough = clamp(float(np.mean(voc_flat[fr0:fr1])) ** 0.35, 0.0, 1.0)
            f0_slice = f0[fr0:fr1]
            vf_slice = voiced_flag[fr0:fr1]
            valid_f0 = f0_slice[np.logical_and(vf_slice, np.isfinite(f0_slice))]
            if len(valid_f0) >= 4:
                semitones = 12.0 * np.log2(valid_f0 / np.median(valid_f0))
                # Std dev of 6 semitones -> 1.0 pitch expressivity
                v_pitch_var = clamp(float(np.std(semitones)) / 6.0, 0.0, 1.0)
            else:
                v_pitch_var = 0.0
        else:
            v_rough, v_pitch_var = 0.0, 0.0

        stems_out.append(
            StemProfile(
                Vocals_Energy=r3(e_v / total),
                Drums_Energy=r3(e_d / total),
                Bass_Energy=r3(e_b / total),
                Other_Energy=r3(e_o / total),
                Vocal_Roughness=r3(v_rough),
                Vocal_Pitch_Var=r3(v_pitch_var),
            )
        )

    return stems_out, f"Demucs(htdemucs on {device})"


# ---------------------------------------------------------------------------
# Optional Tier 2: Lyrics Loading (LRC / Plain Text / Offline Whisper)
# ---------------------------------------------------------------------------

LRC_PATTERN = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)")

def load_lyrics_from_file(lyrics_path: Path, duration_sec: float) -> Tuple[List[LyricSpan], str]:
    """
    Parse either timestamped .lrc lyrics or a plain-text lyric sheet (split by blank lines).
    Leaves Annotated = False so semantic appraisal stays explicit in Uypocode Guided mode.
    """
    raw = lyrics_path.read_text(encoding="utf-8").strip()
    if not raw:
        return [], "Lyrics file was empty"

    # Attempt timestamped LRC parse first
    lrc_rows: List[Tuple[float, str]] = []
    for line in raw.splitlines():
        m = LRC_PATTERN.match(line.strip())
        if m:
            mins = int(m.group(1))
            secs = float(m.group(2))
            text = m.group(3).strip()
            if text:
                lrc_rows.append((mins * 60.0 + secs, text))

    if lrc_rows:
        lrc_rows.sort(key=lambda x: x[0])
        spans: List[LyricSpan] = []
        for idx, (t_start, text) in enumerate(lrc_rows):
            t_end = lrc_rows[idx + 1][0] if idx + 1 < len(lrc_rows) else duration_sec
            spans.append(
                LyricSpan(
                    Start_Sec=round(t_start, 2),
                    End_Sec=round(max(t_start + 0.5, t_end), 2),
                    Text_Content=text,
                    Annotated=False,
                )
            )
        return spans, f"Timestamped LRC ({lyrics_path.name})"

    # Fallback: split plain lyric text by stanzas and distribute evenly across track duration
    stanzas = [block.strip() for block in re.split(r"\n\s*\n", raw) if block.strip()]
    if not stanzas:
        return [], "No stanzas detected in lyric sheet"

    step = duration_sec / len(stanzas)
    spans = []
    for idx, stanza in enumerate(stanzas):
        clean_text = " / ".join(line.strip() for line in stanza.splitlines() if line.strip())
        spans.append(
            LyricSpan(
                Start_Sec=round(idx * step, 2),
                End_Sec=round((idx + 1) * step, 2),
                Text_Content=clean_text,
                Annotated=False,
            )
        )
    return spans, f"Plain lyric sheet ({lyrics_path.name}; stanza timestamps heuristically distributed)"


def transcribe_whisper_optional(file_path: Path, model_size: str = "base") -> Tuple[List[LyricSpan], str]:
    """Offline Whisper speech-to-text transcription producing unannotated Lyric_Spans."""
    try:
        import whisper
    except ImportError:
        return [], "Missing_Capability(openai-whisper not installed; Lyrics omitted honestly)"

    model = whisper.load_model(model_size)
    result = model.transcribe(str(file_path))
    spans: List[LyricSpan] = []
    for seg in result.get("segments", []):
        txt = str(seg.get("text", "")).strip()
        if txt:
            spans.append(
                LyricSpan(
                    Start_Sec=round(float(seg["start"]), 2),
                    End_Sec=round(float(seg["end"]), 2),
                    Text_Content=txt,
                    Annotated=False,
                )
            )
    return spans, f"Offline Whisper ({model_size})"


# ---------------------------------------------------------------------------
# Serializers: JSON & Canonical Uypocode v6.0
# ---------------------------------------------------------------------------

def _uypo_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _uypo_bool(val: bool) -> str:
    return "True" if val else "False"


def bundle_to_uypocode(bundle: AudioAnalysisBundle, var_name: str = "Extracted_Bundle") -> str:
    """Emit canonical Uypocode v6.0 source code ready to run against Music@"1.0.0"."""
    src = bundle.Source
    lines: List[str] = [
        'Import Emotions@"1.0.0"',
        'Import Music@"1.0.0"',
        "",
        f'// Generated offline by music_extractor.py — {bundle.Extractor_Note}',
        f"{var_name} := Music.Audio_Analysis_Bundle.New(",
        "    Source = Music.Audio_Source.New(",
        f'        Title        = "{_uypo_escape(src.Title)}",',
        f'        Artist       = "{_uypo_escape(src.Artist)}",',
        f'        File_Path    = "{_uypo_escape(src.File_Path)}",',
        f'        Format       = "{_uypo_escape(src.Format)}",',
        f"        Sample_Rate  = {src.Sample_Rate},",
        f"        Duration_Sec = {src.Duration_Sec},",
        f"        Channels     = {src.Channels}",
        "    ),",
        f"    Global_BPM   = {bundle.Global_BPM},",
        f'    Key_Estimate = "{_uypo_escape(bundle.Key_Estimate)}",',
        "    Windows = [",
    ]

    for i, w in enumerate(bundle.Windows):
        comma = "," if i < len(bundle.Windows) - 1 else ""
        lines.append(
            "        Music.Frame_Features.New("
            f"Start_Sec = {w.Start_Sec}, End_Sec = {w.End_Sec}, "
            f"Tempo_BPM = {w.Tempo_BPM}, RMS_Energy = {w.RMS_Energy}, "
            f"Dynamic_Range = {w.Dynamic_Range}, Spectral_Centroid = {w.Spectral_Centroid}, "
            f"Spectral_Flux = {w.Spectral_Flux}, Spectral_Flatness = {w.Spectral_Flatness}, "
            f"Onset_Density = {w.Onset_Density}, Beat_Stability = {w.Beat_Stability}, "
            f"Mode_Valence_Hint = {w.Mode_Valence_Hint}, Harmonic_Dissonance = {w.Harmonic_Dissonance}, "
            f"Percussive_Ratio = {w.Percussive_Ratio}, Low_End_Weight = {w.Low_End_Weight}){comma}"
        )
    lines.append("    ],")

    lines.append("    Stems = [")
    for i, s in enumerate(bundle.Stems):
        comma = "," if i < len(bundle.Stems) - 1 else ""
        lines.append(
            "        Music.Stem_Profile.New("
            f"Vocals_Energy = {s.Vocals_Energy}, Drums_Energy = {s.Drums_Energy}, "
            f"Bass_Energy = {s.Bass_Energy}, Other_Energy = {s.Other_Energy}, "
            f"Vocal_Roughness = {s.Vocal_Roughness}, Vocal_Pitch_Var = {s.Vocal_Pitch_Var}){comma}"
        )
    lines.append("    ],")

    lines.append("    Lyrics = [")
    for i, lyr in enumerate(bundle.Lyrics):
        comma = "," if i < len(bundle.Lyrics) - 1 else ""
        lines.append(
            "        Music.Lyric_Span.New("
            f"Start_Sec = {lyr.Start_Sec}, End_Sec = {lyr.End_Sec}, "
            f'Text_Content = "{_uypo_escape(lyr.Text_Content)}", '
            f'Delivery_Tag = "{_uypo_escape(lyr.Delivery_Tag)}", '
            f"Semantic_Valence = {lyr.Semantic_Valence}, Semantic_Gravity = {lyr.Semantic_Gravity}, "
            f'Agency_Stance = "{_uypo_escape(lyr.Agency_Stance)}", '
            f"Annotated = {_uypo_bool(lyr.Annotated)}){comma}"
        )
    lines.append("    ],")
    lines.append(f'    Extractor_Note = "{_uypo_escape(bundle.Extractor_Note)}"')
    lines.append(")")
    lines.append("")
    lines.append('// Run through default AI interpreter:')
    lines.append('Listener := Music.Default_Music_Interpreter(Name = "Offline_Audio_Listener")')
    lines.append(f"Report   := Listener.Interpret_Work(Bundle = {var_name})")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Offline Python MIR extractor producing Uypocode Music@1.0.0 Audio_Analysis_Bundle files."
    )
    p.add_argument("audio_file", type=Path, help="Path to offline WAV/FLAC/OGG/MP3 audio file")
    p.add_argument("--title", type=str, default=None, help="Track title (defaults to filename stem)")
    p.add_argument("--artist", type=str, default="Unknown", help="Artist name")
    p.add_argument(
        "--segment",
        choices=["fixed", "auto"],
        default="auto",
        help="Windowing mode: 'auto' (agglomerative structural sections) or 'fixed' (fixed-second slices)",
    )
    p.add_argument("--window-sec", type=float, default=15.0, help="Window length in seconds when --segment fixed")
    p.add_argument("--sections", type=int, default=8, help="Target section count when --segment auto")
    p.add_argument("--stems", action="store_true", help="Enable offline 4-stem separation (requires demucs + torch)")
    p.add_argument("--lyrics", type=Path, default=None, help="Optional .lrc or plain .txt lyric sheet")
    p.add_argument("--whisper", action="store_true", help="Run offline Whisper transcription (requires openai-whisper)")
    p.add_argument("--whisper-model", type=str, default="base", help="Whisper model size (tiny/base/small/medium)")
    p.add_argument(
        "--format",
        choices=["json", "uypo", "both"],
        default="both",
        help="Output format: JSON bundle, Uypocode v6.0 snippet, or both",
    )
    p.add_argument("--out-dir", type=Path, default=Path("."), help="Directory for generated output files")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    notes: List[str] = ["Offline MIR (soundfile + librosa + NumPy)"]

    y, sr, source = load_audio_offline(
        file_path=args.audio_file,
        title=args.title,
        artist=args.artist,
    )

    global_bpm, global_key, windows, time_spans = extract_mir_features(
        y=y,
        sr=sr,
        segment_mode=args.segment,
        window_sec=args.window_sec,
        num_sections=args.sections,
    )
    notes.append(f"Segmentation={args.segment}({len(windows)} windows)")

    stems: List[StemProfile] = []
    if args.stems:
        stems, stem_note = extract_stems_optional(args.audio_file, time_spans)
        if stem_note:
            notes.append(stem_note)
            if "Missing_Capability" in stem_note:
                print(f"[WARN] {stem_note}", file=sys.stderr)

    lyrics: List[LyricSpan] = []
    if args.lyrics is not None:
        lyrics, lyr_note = load_lyrics_from_file(args.lyrics, source.Duration_Sec)
        notes.append(lyr_note)
    elif args.whisper:
        lyrics, w_note = transcribe_whisper_optional(args.audio_file, model_size=args.whisper_model)
        notes.append(w_note)
        if "Missing_Capability" in w_note:
            print(f"[WARN] {w_note}", file=sys.stderr)

    bundle = AudioAnalysisBundle(
        Source=source,
        Global_BPM=global_bpm,
        Key_Estimate=global_key,
        Windows=windows,
        Stems=stems,
        Lyrics=lyrics,
        Extractor_Note="; ".join(notes),
    )

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stem_name = args.audio_file.stem

    if args.format in ("json", "both"):
        json_path = args.out_dir / f"{stem_name}.bundle.json"
        json_path.write_text(
            json.dumps(dataclasses.asdict(bundle), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"[OK] Wrote JSON bundle: {json_path}")

    if args.format in ("uypo", "both"):
        uypo_path = args.out_dir / f"{stem_name}.bundle.uypo"
        uypo_path.write_text(bundle_to_uypocode(bundle), encoding="utf-8")
        print(f"[OK] Wrote Uypocode v6 bundle: {uypo_path}")

    print(
        f"[SUMMARY] '{source.Title}' | {source.Duration_Sec}s | "
        f"{global_bpm} BPM | {global_key} | {len(windows)} windows | "
        f"{len(stems)} stem profiles | {len(lyrics)} lyric spans"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())