import os
import librosa
import numpy as np

# Глобальный объект для накопления метрик
DIAGNOSTIC_STORAGE = {}


def extract_diagnostic_features(file_path):
    try:
        y, sr = librosa.load(file_path, sr=22050, offset=30, duration=20, mono=True)
    except Exception as e:
        print(f"❌ Ошибка чтения {os.path.basename(file_path)}: {e}")
        return None

    if np.max(np.abs(y)) < 0.005:
        return "EMPTY"

    # 1. MFCC и его производные (Изменение тембра)
    mfcc = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=13)
    delta1 = librosa.feature.delta(mfcc, order=1)
    delta2 = librosa.feature.delta(mfcc, order=2)

    d1_var = float(np.var(delta1[1:6]))
    d2_var = float(np.var(delta2[1:6]))

    # 2. Спектральный контраст
    contrast = float(np.mean(librosa.feature.spectral_contrast(y=y, sr=sr, n_fft=2048)))

    # 3. Чистота гармоник (HNR)
    y_harmonic, y_percussive = librosa.effects.hpss(y)
    hnr = float(np.sum(y_harmonic**2) / (np.sum(y_percussive**2) + 1e-6))

    # 4. Спектральный спад (Rolloff 85% и 50%)
    rolloff_85 = librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.85)
    rolloff_mean = float(np.mean(rolloff_85))
    rolloff_std = float(np.std(rolloff_85))

    rolloff_50 = librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.50)
    rolloff_50_mean = float(np.mean(rolloff_50))

    # 5. Спектральная плоскость (Flatness)
    flatness = librosa.feature.spectral_flatness(y=y)
    flatness_mean = float(np.mean(flatness))
    flatness_std = float(np.std(flatness))

    # 6. Спектральный центроид (Яркость)
    centroid = librosa.feature.spectral_centroid(y=y, sr=sr)
    centroid_mean = float(np.mean(centroid))
    centroid_std = float(np.std(centroid))

    # 7. Нулевые пересечения (ZCR)
    zcr = librosa.feature.zero_crossing_rate(y)
    zcr_mean = float(np.mean(zcr))

    # [НОВЫЕ ДАННЫЕ ДЛЯ ОТЛАДКИ ЖАНРОВ]
    # 8. Спектральный наклон (Slope)
    stft = np.abs(librosa.stft(y))
    magnitude = np.mean(stft, axis=1)
    freqs = librosa.fft_frequencies(sr=sr)
    slope, _ = np.polyfit(freqs, magnitude, 1)

    # 9. Динамика изменений (Spectral Flux через Onset)
    flux_mean = float(np.mean(librosa.onset.onset_strength(y=y, sr=sr)))

    # 10. Доля саб-баса до 100 Гц
    idx_100hz = np.where(freqs <= 100)[0][-1] if any(freqs <= 100) else 5
    sub_bass_energy = np.sum(magnitude[:idx_100hz])
    total_energy = np.sum(magnitude) + 1e-6
    sub_bass_ratio = float(sub_bass_energy / total_energy)

    return {
        "D1_Var": d1_var,
        "D2_Var": d2_var,
        "Contrast": contrast,
        "HNR": hnr,
        "Rolloff_Mean": rolloff_mean,
        "Rolloff_Std": rolloff_std,
        "Rolloff_50_Mean": rolloff_50_mean,
        "Flatness_Mean": flatness_mean,
        "Flatness_Std": flatness_std,
        "Centroid_Mean": centroid_mean,
        "Centroid_Std": centroid_std,
        "ZCR_Mean": zcr_mean,
        "Slope": slope,
        "Flux_Mean": flux_mean,
        "Sub_Bass_Ratio": sub_bass_ratio
    }


def run_diagnostics(file_path):
    """Молча собирает сигнатуры трека во внутреннее хранилище"""
    track_name = os.path.basename(file_path)
    data = extract_diagnostic_features(file_path)

    if data and data != "EMPTY":
        DIAGNOSTIC_STORAGE[track_name] = data


def commit():
    """Анализирует весь накопленный пул треков, получивших вердикт ИИ,
    выводит статистическую матрицу и генерирует точные рекомендации
    на основе ОБНОВЛЕННЫХ порогов и модификаторов детектора v2.0."""
    if not DIAGNOSTIC_STORAGE:
        print("\n📭 Диагностический лог пуст. Ложных срабатываний или ИИ-треков не обнаружено.")
        return

    total_tracks = len(DIAGNOSTIC_STORAGE)
    metrics = list(next(iter(DIAGNOSTIC_STORAGE.values())).keys())

    # Сбор матриц по каждой метрике
    pool = {metric: [] for metric in metrics}
    for track, data in DIAGNOSTIC_STORAGE.items():
        for metric in metrics:
            pool[metric].append(data[metric])

    print("\n" + "="*80)
    print(f"📊 ОТЧЕТ СВОДНОЙ ДИАГНОСТИКИ ПОТОКА ИИ-ВЕРДИКТОВ (Всего треков: {total_tracks})")
    print("="*80)

    # Таблица распределения признаков
    print(f"{'Метрика спектра':<20} | {'Среднее (Mean)':<14} | {'Ст. Откл (STD)':<14} | {'Мин (Min)':<10} | {'Макс (Max)':<10}")
    print("-"*80)

    stats = {}
    for metric in metrics:
        arr = np.array(pool[metric])
        stats[metric] = {
            "mean": np.mean(arr),
            "std": np.std(arr),
            "min": np.min(arr),
            "max": np.max(arr)
        }
        print(f"{metric:<20} | {stats[metric]['mean']:<14.5f} | {stats[metric]['std']:<14.5f} | {stats[metric]['min']:<10.4f} | {stats[metric]['max']:<10.4f}")

    print("="*80)

    DIAGNOSTIC_STORAGE.clear()
