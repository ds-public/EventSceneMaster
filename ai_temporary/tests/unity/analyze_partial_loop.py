"""Unity DSP 波形から部分ループの位置を検証し、境界の試聴 WAV を切り出す。"""

import argparse
import json
from pathlib import Path
import wave

import numpy as np


def read_pcm(path):
    with wave.open(str(path), "rb") as stream:
        if stream.getnchannels() != 2 or stream.getsampwidth() != 2:
            raise ValueError("ステレオ PCM16 が必要です。")
        rate = stream.getframerate()
        data = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").reshape(-1, 2)
        return rate, data


def locate(captured, expected, hint):
    # 境界をまたぐ参照波形と DSP の相関から、区間の先頭フレームを求める。
    begin = max(0, hint - 4800)
    end = min(len(captured), hint + len(expected) + 4800)
    signal = captured[begin:end, 0].astype(float)
    reference = expected[:, 0].astype(float)
    size = 1 << (len(signal) + len(reference) - 1).bit_length()
    cross = np.fft.irfft(np.fft.rfft(signal, size) * np.fft.rfft(reference[::-1], size), size)
    dots = cross[len(reference) - 1:len(signal)]
    powers = np.concatenate(([0], np.cumsum(signal * signal)))
    denominator = np.sqrt((powers[len(reference):] - powers[:-len(reference)]) * np.dot(reference, reference))
    scores = np.divide(dots, denominator, out=np.zeros_like(dots), where=denominator > 0)
    best = int(np.argmax(scores))
    return begin + best, float(scores[best])


def boundary_metrics(pcm, boundary, radius):
    neighborhood = pcm[boundary - radius:boundary + radius].astype(np.int32)
    silence = np.all(np.abs(neighborhood) <= 1, axis=1)
    runs = np.split(silence, np.flatnonzero(np.diff(silence)) + 1)
    return {
        "previous_pcm16": pcm[boundary - 1].tolist(),
        "next_pcm16": pcm[boundary].tolist(),
        "step_pcm16": (pcm[boundary].astype(np.int32) - pcm[boundary - 1]).tolist(),
        "nearby_max_step_pcm16": int(np.abs(np.diff(neighborhood, axis=0)).max()),
        "longest_near_silence_frames": max((len(run) for run in runs if run[0]), default=0),
    }


def analyze(source_path, evidence, audio_path):
    state = json.loads((evidence / "unity.json").read_text(encoding="utf-8"))
    rate, source = read_pcm(source_path)
    output_rate, captured = read_pcm(evidence / "unity-partial-loop.wav")
    if rate != output_rate or rate != state["rate"]:
        raise ValueError("素材と DSP でサンプルレートが一致しません。")
    start, end = state["loopStart"], state["loopEndExclusive"]
    interval = end - start
    radius = rate // 50
    reference = np.concatenate((source[end - radius:end], source[start:start + radius]))
    boundaries = []
    hint = state["wrapOutputFrames"][0] - radius
    for frame in state["wrapOutputFrames"][:3]:
        # 音声コールバックの先読み分は DSP に流れていない場合がある。
        if frame + radius > len(captured):
            continue
        location, score = locate(captured, reference, hint)
        actual = location + radius
        if score < .99:
            raise ValueError(f"境界の相関がしきい値未満です: {score:.6f}")
        if boundaries and actual - boundaries[-1]["dsp_frame"] != interval:
            raise ValueError("DSP の折り返し間隔が smpl の区間長と一致しません。")
        boundaries.append({"dsp_frame": actual, "correlation": score,
                           **boundary_metrics(captured, actual, radius)})
        hint = location + interval
    if len(boundaries) < 2:
        raise ValueError("２回以上の折り返しを DSP 波形で照合できません。")

    begin = boundaries[0]["dsp_frame"] - rate // 2
    finish = min(len(captured), boundaries[-1]["dsp_frame"] + rate // 2)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(audio_path), "wb") as output:
        output.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes(captured[begin:finish].tobytes())
    report = {
        **state, "loopLength": interval,
        "original_boundary": boundary_metrics(reference, radius, radius),
        "boundaries": boundaries,
        "listening_duration_seconds": (finish - begin) / rate,
        "listening_boundary_seconds": [(item["dsp_frame"] - begin) / rate for item in boundaries],
    }
    (evidence / "analysis.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("listening_wav", type=Path)
    args = parser.parse_args()
    print(json.dumps(analyze(args.source, args.evidence, args.listening_wav), indent=2))
