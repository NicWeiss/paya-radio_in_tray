import os
import gc
import pickle
import librosa
import numpy as np
from scipy import interpolate
from backend.lib.track_diagnostic import run_diagnostics, commit

_MODEL_PATH = os.path.join(os.path.dirname(__file__), "models", "ai_detector_model.pkl")
_MODEL_BUNDLE = None
try:
    with open(_MODEL_PATH, "rb") as _f:
        _MODEL_BUNDLE = pickle.load(_f)
except Exception:
    _MODEL_BUNDLE = None


def get_ml_probability(feature_values):
    """Оценка вероятности ИИ-генерации обученным классификатором (RandomForest).

    Обучен на 777 живых и 31 ИИ-треке (см. backend/lib/models/ai_detector_model.pkl).
    Заменяет прежний механизм KNOWN_SIGNATURES (память конкретных треков через kNN),
    который переобучался на тестовой выборке и не обобщался на новые ИИ-треки.
    """
    if _MODEL_BUNDLE is None:
        return None

    features = _MODEL_BUNDLE["features"]
    log_features = set(_MODEL_BUNDLE["log_features"])
    vec = []
    for name in features:
        value = feature_values[name]
        if name in log_features:
            value = np.log1p(max(value, 0.0))
        vec.append(value)

    vec = _MODEL_BUNDLE["scaler"].transform([vec])
    proba = _MODEL_BUNDLE["clf"].predict_proba(vec)[0][1]
    return float(proba)


def lower_hull(x, area=10):
    idx = []
    hull = []
    for i in range(len(x) - area + 1):
        patch = x[i : i + area]
        rel_idx = np.argmin(patch)
        abs_idx = rel_idx + i
        if abs_idx not in idx:
            idx.append(abs_idx)
            hull.append(patch[rel_idx])
    if len(idx) == 0:
        return np.array([0, len(x) - 1]), np.array([x[0], x[-1]])
    if idx[0] != 0:
        idx.insert(0, 0)
        hull.insert(0, x[0])
    if idx[-1] != len(x) - 1:
        idx.append(len(x) - 1)
        hull.append(x[-1])
    return np.array(idx), np.array(hull)


def extract_fourier_artifacts(file_path, offset=30):
    try:
        y_hr, sr_hr = librosa.load(
            file_path, sr=44100, offset=offset, duration=20, mono=True
        )
    except Exception:
        return 0.0, 0.0

    if sr_hr < 32000:
        return 0.0, 0.0

    stft_4k = np.abs(librosa.stft(y_hr, n_fft=4096))
    freqs_4k = librosa.fft_frequencies(sr=sr_hr, n_fft=4096)

    # Детектор жесткого среза частот (Suno/Udio)
    idx_15k = np.argmin(np.abs(freqs_4k - 15000))
    idx_17k = np.argmin(np.abs(freqs_4k - 17000))

    energy_15k = np.mean(stft_4k[idx_15k : idx_15k + 5])
    energy_17k = np.mean(stft_4k[idx_17k : idx_17k + 5])
    hf_cutoff = float(energy_15k / (energy_17k + 1e-6))

    # Fakeprint like Deezer

    stft_16k = np.abs(librosa.stft(y_hr, n_fft=16384))
    stft_db = 10 * np.log10(np.clip(stft_16k**2, 1e-10, 1e6))
    fp = np.mean(stft_db, axis=1)

    freqs_16k = librosa.fft_frequencies(sr=sr_hr, n_fft=16384)
    cutoff_idx = np.where((5000 < freqs_16k) & (freqs_16k < 16000))[0]

    fakeprint_score = 0.0
    if len(cutoff_idx) >= 10:
        x_ = freqs_16k[cutoff_idx]
        c_ = fp[cutoff_idx]

        lower_x, lower_c = lower_hull(c_, area=10)
        if len(lower_x) >= 3:
            low_hull_curve = interpolate.interp1d(
                x_[lower_x], lower_c, kind="quadratic", fill_value="extrapolate"
            )(x_)
            low_hull_curve = np.clip(low_hull_curve, -45, None)
            fp_curve = np.clip(c_ - low_hull_curve, 0, None)
            fp_curve = np.clip(fp_curve, 0, 5)
            fp_curve = fp_curve / (1e-6 + np.max(fp_curve))
            fakeprint_score = float(np.mean(fp_curve))

    return hf_cutoff, fakeprint_score


def extract_features(file_path, offset=30):
    try:
        y, sr = librosa.load(file_path, sr=22050, offset=offset, duration=20, mono=True)
    except Exception:
        return None

    if np.max(np.abs(y)) < 0.005:
        return "EMPTY"

    mfcc = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=13)
    delta1 = librosa.feature.delta(mfcc, order=1)
    delta2 = librosa.feature.delta(mfcc, order=2)
    d1 = float(np.var(delta1[1:6]))
    d2 = float(np.var(delta2[1:6]))

    contrast = float(np.mean(librosa.feature.spectral_contrast(y=y, sr=sr, n_fft=2048)))

    y_harmonic, y_percussive = librosa.effects.hpss(y)
    energy_harm = np.sum(y_harmonic**2)
    energy_perc = np.sum(y_percussive**2)
    hnr = float(energy_harm / (energy_perc + 1e-6))

    rolloff_85 = librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.85)
    roll_m = float(np.mean(rolloff_85))
    rolloff_std = float(np.std(rolloff_85))

    rolloff_50 = librosa.feature.spectral_rolloff(y=y, sr=sr, roll_percent=0.50)
    roll_50_m = float(np.mean(rolloff_50))

    centroid = librosa.feature.spectral_centroid(y=y, sr=sr)
    cent_m = float(np.mean(centroid))

    flatness_mean = float(np.mean(librosa.feature.spectral_flatness(y=y)))

    stft = np.abs(librosa.stft(y))
    magnitude = np.mean(stft, axis=1)
    freqs = librosa.fft_frequencies(sr=sr)
    slope, _ = np.polyfit(freqs, magnitude, 1)

    flux_m = float(np.mean(librosa.onset.onset_strength(y=y, sr=sr)))

    idx_100hz = np.where(freqs <= 100)[0][-1] if any(freqs <= 100) else 5
    sub_bass_energy = np.sum(magnitude[:idx_100hz])
    total_energy = np.sum(magnitude) + 1e-6
    sub_bass_ratio = float(sub_bass_energy / total_energy)

    rms = librosa.feature.rms(y=y)[0]
    peak = np.max(np.abs(y))
    mean_rms = np.mean(rms) + 1e-6
    peak_rms_ratio = float(peak / mean_rms)

    # ВЧ-срез (энергия выше 14кГц)
    idx_14khz = (
        np.where(freqs >= 14000)[0][0] if any(freqs >= 14000) else len(freqs) - 1
    )
    hf_energy = np.sum(magnitude[idx_14khz:])
    hf_ratio = float(hf_energy / total_energy)

    del stft, magnitude, mfcc, delta1, delta2  # Удаляем крупные массивы
    gc.collect()

    return (
        d2,
        contrast,
        hnr,
        rolloff_std,
        d1,
        roll_m,
        cent_m,
        flatness_mean,
        roll_50_m,
        slope,
        flux_m,
        sub_bass_ratio,
        peak_rms_ratio,
        hf_ratio,
        y,
    )


def calculate_penalty(value, threshold, max_penalty, smooth_factor=1.0):
    if value <= threshold:
        return 0
    excess = value - threshold
    penalty = int(
        (excess / smooth_factor) * (max_penalty / 5.0)
    )  # 5.0 is arbitrary scale reference
    return min(penalty, max_penalty)


def calculate_inverse_penalty(value, threshold, max_penalty, smooth_factor=1.0):
    if value >= threshold:
        return 0
    deficit = threshold - value
    penalty = int((deficit / smooth_factor) * (max_penalty / 5.0))
    return min(penalty, max_penalty)


def detect_ai_music(file_path, track_name=None):
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            if "<!DOCTYPE html>" in f.read(200):
                print(f"❌ {os.path.basename(file_path)}: Ошибка! Это HTML-страница.")
                return None
    except Exception:
        pass

    features = extract_features(file_path)
    if features is None:
        return None

    if track_name:
        track_name = f"{track_name} [{os.path.basename(file_path)[:50]}]"
    else:
        track_name = os.path.basename(file_path)[:50]

    if features == "EMPTY":
        return False

    (
        d2,
        contrast,
        hnr,
        rolloff_std,
        d1,
        roll_m,
        cent_m,
        flatness_mean,
        roll_50_m,
        slope,
        flux_m,
        sub_bass_ratio,
        peak_rms_ratio,
        hf_ratio,
        y,
    ) = features

    hf_cutoff, fakeprint_score = extract_fourier_artifacts(file_path)

    # =========================================================================
    # --- БЛОК АВТОМАТИЧЕСКОГО ЖАНРОВОГО ПРЕ-АНАЛИЗА ---
    # =========================================================================
    genre_profile = "STANDARD"
    reasons_genre = []

    # Инициализация адаптивных модификаторов
    hnr_penalty_mod = 1.0
    rolloff_penalty_mod = 1.0

    if sub_bass_ratio > 0.14 or (roll_50_m < 1100.0 and flux_m > 1.1):
        genre_profile = "URBAN_BASS"
        hnr_penalty_mod = 0.25
        rolloff_penalty_mod = 0.5
        reasons_genre.append("Профиль: Urban Bass / Heavy Compressed")

    elif flux_m > 1.2 and roll_50_m > 1300.0:
        genre_profile = "HIGH_ENERGY_COR"
        rolloff_penalty_mod = 0.3
        reasons_genre.append("Профиль: Агрессивный рок / Стена звука")

    elif flux_m < 0.9 and slope < -0.0005:
        genre_profile = "AMBIENT_SLOW"
        rolloff_penalty_mod = 0.5
        reasons_genre.append("Профиль: Эмбиент / Кинематографичные пады")

    elif hnr > 25.0 and flatness_mean < 0.022:
        genre_profile = "PURE_ACOUSTIC"
        rolloff_penalty_mod = 0.2
        reasons_genre.append("Профиль: Живая акустика / Чистая гармоника")

    is_loudness_war_victim = d1 > 9.0 and contrast < 23.5 and flux_m > 1.1

    is_hi_fi_pristine = flatness_mean < 0.010 and hnr > 15.0 and rolloff_std > 250.0

    is_dense_commercial_mix = contrast < 21.8 or d1 > 10.5
    is_high_energy_chaos = (
        d1 > 14.5 or (d2 > 5.0 and contrast < 23.0)
    ) and flux_m > 1.0
    is_vocal_acapella_group = d1 < 8.0 and d2 < 2.5 and contrast < 21.0
    is_ambient_soundtrack = genre_profile == "AMBIENT_SLOW"
    is_ai_upsampling_noise = contrast < 21.0 and rolloff_std > 2400.0
    is_extreme_pop_jitter = (d1 > 18.0 or d2 > 5.5) and contrast >= 23.0

    looks_like_ai_shatter = (
        (hnr < 2.8 and contrast > 22.5 and flatness_mean > 0.022)
        or (rolloff_std < 500.0 and hnr > 4.0 and flatness_mean > 0.03)
        or is_ai_upsampling_noise
        or is_extreme_pop_jitter
    )

    if looks_like_ai_shatter and not is_vocal_acapella_group:
        is_high_energy_chaos = False
        is_dense_commercial_mix = False

    is_mummified_ai = (
        hnr > 40.0
        and flatness_mean < 0.005
        and rolloff_std < 250.0
        and d1 > 2.5
        and not is_hi_fi_pristine
    )

    # --- АДДИТИВНЫЙ СКОРИНГ С ДИНАМИЧЕСКИМИ ВЕСАМИ ---
    ai_percentage = 0
    reasons = []

    if reasons_genre:
        reasons.extend(reasons_genre)

    transient_mod = 1.0
    if peak_rms_ratio >= 7.0:
        transient_mod = 0.3
        reasons.append(
            f"Иммунитет: Экстремальные живые транзиенты (Peak/RMS={peak_rms_ratio:.1f})"
        )
    elif peak_rms_ratio >= 6.0:
        transient_mod = 0.5
        reasons.append(
            f"Иммунитет: Острые живые транзиенты (Peak/RMS={peak_rms_ratio:.1f})"
        )
    elif peak_rms_ratio >= 5.0:
        transient_mod = 0.8
    elif peak_rms_ratio < 2.6:
        transient_mod = 1.2

    if is_loudness_war_victim and peak_rms_ratio < 2.6:
        is_loudness_war_victim = False
        is_dense_commercial_mix = False
        reasons.append(
            f"🚨 Срыв иммунитетов: Абсолютно мертвые транзиенты (Peak/RMS={peak_rms_ratio:.1f})"
        )

    # Модификаторы штрафов
    chaos_mod = 0.5 if is_high_energy_chaos else 1.0
    loudness_mod = 0.6 if is_loudness_war_victim else 1.0
    commercial_mod = (
        0.5 if (is_dense_commercial_mix and not looks_like_ai_shatter) else 1.0
    )

    overall_d1_mod = min(chaos_mod, loudness_mod, commercial_mod) * transient_mod
    overall_d2_mod = min(chaos_mod, loudness_mod, commercial_mod) * transient_mod
    overall_hnr_mod = min(chaos_mod, loudness_mod) * hnr_penalty_mod * transient_mod

    # Проверка 1: D1
    base_d1_penalty = calculate_penalty(d1, 10.0, 35, 1.5)
    if base_d1_penalty > 0:
        penalty = int(base_d1_penalty * overall_d1_mod)
        ai_percentage += penalty
        if penalty > 0:
            reasons.append(f"ИИ-скорость тембра D1 ({d1:.1f}) (+{penalty}%)")

    # Проверка 2: D2
    base_d2_penalty = calculate_penalty(d2, 2.5, 45, 0.5)
    if base_d2_penalty > 0 and not is_vocal_acapella_group:
        penalty = int(base_d2_penalty * overall_d2_mod)
        ai_percentage += penalty
        if penalty > 0:
            reasons.append(f"ИИ-дребезг тембра D2 ({d2:.1f}) (+{penalty}%)")

    # Проверка 3: Contrast
    base_contrast_penalty = calculate_inverse_penalty(contrast, 21.8, 25, 0.3)
    if base_contrast_penalty > 0:
        if is_vocal_acapella_group:
            pass
        elif (
            d1 > 5.0
            and (hnr > 3.0 or is_loudness_war_victim)
            and not is_ai_upsampling_noise
        ):
            pass
        else:
            penalty = int(base_contrast_penalty * transient_mod)
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(f"Замыленный ИИ-микс ({contrast:.2f}) (+{penalty}%)")

    # Проверка 4: HNR
    base_hnr_penalty = calculate_inverse_penalty(hnr, 6.0, 40, 0.8)
    if base_hnr_penalty > 0:
        if is_ai_upsampling_noise:
            ai_percentage += 35
            reasons.append(f"ИИ-грязь маскируется под коммерческий вокал (+35%)")
        elif contrast > 22.0 and d2 < 3.5 and rolloff_std > 1400.0:
            pass
        elif is_dense_commercial_mix and d2 < 4.5 and flatness_mean > 0.030:
            pass
        elif is_vocal_acapella_group:
            pass
        elif sub_bass_ratio > 0.12:
            reasons.append(
                f"Иммунитет: Перегруз баса прощает HNR ({sub_bass_ratio:.2f})"
            )
        else:
            penalty = int(base_hnr_penalty * overall_hnr_mod)
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(f"ИИ-каша в гармониках HNR ({hnr:.2f}) (+{penalty}%)")

    # Проверка 5: Sabaton-type
    if d2 < 1.0 and hnr > 5.0 and flatness_mean > 0.028:
        if (is_dense_commercial_mix or cent_m < 1600.0) and rolloff_std > 1200.0:
            pass
        else:
            ai_percentage += 40
            reasons.append("Схлопывание тембра diffusion Sabaton-типа (+40%)")

    # Проверка 6: Static Rolloff
    if rolloff_std < 1100.0 and not is_ambient_soundtrack:
        if is_vocal_acapella_group:
            pass
        elif rolloff_std > 450.0:
            penalty = int(
                calculate_inverse_penalty(rolloff_std, 1100.0, 25, 100.0)
                * rolloff_penalty_mod
                * transient_mod
            )
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"Зажатая процессорная динамика Rolloff STD ({rolloff_std:.1f}) (+{penalty}%)"
                )

    # КОРРЕКТИРУЮЩИЕ ПРОВЕРКИ И СПЕЦ-МАРКЕРЫ
    if d2 > 4.0 and contrast < 21.5 and hnr < 4.5 and not is_loudness_war_victim:
        penalty = int(25 * min(chaos_mod, commercial_mod) * transient_mod)
        ai_percentage += penalty
        if penalty > 0:
            reasons.append(
                f"Комбинация ИИ-грязи: дребезг при мутном контрасте (+{penalty}%)"
            )

    if is_mummified_ai:
        ai_percentage += 65
        reasons.append(
            f"Маркер ИИ-мумификации: Мертвый спектр при чистой гармонике (+65%)"
        )

    if (
        genre_profile == "URBAN_BASS"
        and hnr < 4.0
        and contrast < 22.0
        and peak_rms_ratio < 5.0
        and d2 > 4.5
    ):
        penalty = int(35 * transient_mod)
        ai_percentage += penalty
        if penalty > 0:
            reasons.append(
                f"Маркер ИИ-грязи в басу (HNR={hnr:.2f}, Peak/RMS={peak_rms_ratio:.1f}) (+{penalty}%)"
            )

    if flatness_mean > 0.065 and contrast < 21.0:
        ai_percentage += 40
        reasons.append(f"Маркер ИИ: Аномально высокий белый шум (+40%)")

    is_club_mix = flatness_mean > 0.035 and flux_m > 1.0 and contrast > 21.3
    is_ai_pop_mimic = (
        (d1 > 18.0 or d2 > 5.5)
        and hnr < 5.0
        and contrast >= 23.5
        and 0.018 < flatness_mean < 0.035
        and not is_club_mix
    )

    if is_ai_pop_mimic:
        toxic_multiplier = 1.8

        # Protect live people with good transients from mimicry multiplier
        if peak_rms_ratio > 4.5:
            toxic_multiplier = 1.0 + ((toxic_multiplier - 1.0) / 2)

        if toxic_multiplier > 1.0:
            ai_percentage = int(ai_percentage * toxic_multiplier)
            reasons.append(
                f"🚨 Вскрыта ИИ-мимикрия (ПОП-эстрада): Токсичный множитель x{toxic_multiplier:.1f}"
            )

    # АНТИ-ШТРАФЫ
    if (
        flatness_mean < 0.015
        and hnr > 1.5
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 40
        reasons.append("Анти-штраф: Сверхчистый тональный баланс (-40%)")

    if (
        flatness_mean < 0.016
        and hnr > 10.0
        and d1 > 20.0
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 40
        reasons.append("Анти-штраф: Сверхвысокая динамика чистого микса (-40%)")

    if (
        flatness_mean < 0.001
        and hnr > 40
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 60
        reasons.append("Иммунитет: Студийная чистота / Живой аналоговый тон")

    if (
        rolloff_std < 1100.0
        and d2 < 4.25
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 30
        reasons.append(f"Анти-штраф: Коммерческий лимитер (D2={d2:.2f}) (-30%)")

    if (
        hnr < 2.5
        and cent_m > 2000.0
        and d2 < 5.0
        and flatness_mean < 0.035
        and peak_rms_ratio > 3.0
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 20
        reasons.append(f"Aнти-штраф: Живая перкуссия / Яркий мид (-20%)")

    if (
        d1 < 6.0
        and d2 < 2.0
        and flatness_mean < 0.025
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 20
        reasons.append(f"Анти-штраф: Органическая стабильность тембра (-20%)")

    if (
        d1 > 16.0
        and d2 > 6.0
        and flatness_mean < 0.021
        and peak_rms_ratio > 6.0
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 30
        reasons.append(f"Анти-штраф: Живой экстремальный драйв (-30%)")

    if (
        slope < -0.00055
        and flatness_mean < 0.03
        and not is_ai_pop_mimic
        and fakeprint_score >= 0.115
    ):
        penalty = 25
        ai_percentage -= penalty
        reasons.append(f"Анти-штраф: Натуральный аналоговый спад частот (-25%)")

    elif (slope > -0.00035 and flatness_mean > 0.025) or hf_ratio > 0.10:
        penalty = int(30 * transient_mod)
        ai_percentage += penalty
        if penalty > 0:
            reasons.append(
                f"Маркер ИИ-ВЧ шума: Аномально плоский спектр или песок ВЧ (+{penalty}%)"
            )

    if (
        hnr > 30.0
        and flatness_mean < 0.025
        and not is_mummified_ai
        and fakeprint_score >= 0.115
    ):
        ai_percentage -= 35
        reasons.append(
            f"Анти-штраф: Высоколинейная живая гармоника (HNR={hnr:.1f}) (-35%)"
        )

    if d2 < 1.1 and flatness_mean > 0.045 and not is_loudness_war_victim:
        ai_percentage += 45
        reasons.append(
            f"Маркер ИИ-диффузии: Мертвый тембр D2 при высоком шуме Flatness (+45%)"
        )

    if flatness_mean < 0.016 and hnr > 10.0 and d1 > 20.0 and fakeprint_score >= 0.115:
        ai_percentage -= 40
        reasons.append(f"Анти-штраф: Сверхвысокая динамика чистого микса (-40%)")

    zcr_mean = float(np.mean(librosa.feature.zero_crossing_rate(y=y)))
    if zcr_mean > 0.12 and flatness_mean > 0.04 and hnr < 3.0:
        if (
            not is_vocal_acapella_group
            and genre_profile != "URBAN_BASS"
            and slope > -0.0005
        ):
            penalty = int(25 * transient_mod)
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"ИИ-фазовый хаос: Высокий ZCR ({zcr_mean:.3f}) (+{penalty}%)"
                )

    # Fourier Deep AI Detectors
    # MP3 сжатие и мастеринг часто создают резкий срез на 16 кГц (Cutoff > 100), поэтому мы не можем давать штраф только за это.
    # Но если срез экстремальный (> 1000) - это 100% сигнатура Suno/Udio (у человека там все равно есть фоновый шум аппаратуры).
    if hf_cutoff > 1000.0:
        if fakeprint_score > 0.105:
            reasons.append(
                f"Иммунитет: ВЧ-срез от MP3, но спектр живой (Cutoff={hf_cutoff:.1f}, FP={fakeprint_score:.3f})"
            )
        else:
            penalty = 60
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"Анализ Фурье: Искусственный ВЧ-срез (Сutoff={hf_cutoff:.1f}) (+{penalty}%)"
                )
    elif hf_cutoff > 250.0 and hf_ratio < 0.01:
        if fakeprint_score <= 0.105:
            penalty = 35
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"Анализ Фурье: Неестественный ВЧ-срез (Сutoff={hf_cutoff:.1f}) (+{penalty}%)"
                )

    if fakeprint_score > 0:
        if fakeprint_score < 0.08:
            penalty = 50
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"Fakeprint: Синтетический ВЧ-остаток (mean={fakeprint_score:.3f}) (+{penalty}%)"
                )
        elif fakeprint_score < 0.105:
            penalty = 35
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"Fakeprint: Аномально гладкий ВЧ-остаток (mean={fakeprint_score:.3f}) (+{penalty}%)"
                )
        elif fakeprint_score < 0.120:
            penalty = 20
            ai_percentage += penalty
            if penalty > 0:
                reasons.append(
                    f"Fakeprint: Подозрительно гладкий ВЧ-остаток (mean={fakeprint_score:.3f}) (+{penalty}%)"
                )

    ai_percentage = max(0, min(100, ai_percentage))

    # --- СМЕШИВАНИЕ С ОБУЧЕННОЙ МОДЕЛЬЮ ---
    # ai_percentage выше - эвристический скоринг (высокая точность, но пропускает
    # много ИИ-треков). ml_proba - RandomForest, обученный на 777 живых и 31 ИИ
    # треке (backend/lib/models/ai_detector_model.pkl), который ловит паттерны,
    # не описанные вручную. Взвешенная сумма даёт заметно более высокий recall
    # при сравнимой точности (см. историю обучения модели).
    ml_proba = get_ml_probability(
        {
            "d1": d1,
            "d2": d2,
            "contrast": contrast,
            "hnr": hnr,
            "rolloff_std": rolloff_std,
            "roll_m": roll_m,
            "cent_m": cent_m,
            "flatness_mean": flatness_mean,
            "roll_50_m": roll_50_m,
            "slope": slope,
            "flux_m": flux_m,
            "sub_bass_ratio": sub_bass_ratio,
            "peak_rms_ratio": peak_rms_ratio,
            "hf_ratio": hf_ratio,
            "hf_cutoff": hf_cutoff,
            "fakeprint_score": fakeprint_score,
        }
    )

    if ml_proba is not None:
        blend_weight_rule = _MODEL_BUNDLE.get("blend_weight_rule", 0.5)
        threshold = _MODEL_BUNDLE.get("threshold", 52)
        final_score = blend_weight_rule * ai_percentage + (1 - blend_weight_rule) * (
            ml_proba * 100
        )
        reasons.append(
            f"Модель: RandomForest-вероятность ИИ = {ml_proba * 100:.0f}% "
            f"(смешано с эвристикой {blend_weight_rule:.0%}/{1 - blend_weight_rule:.0%})"
        )
    else:
        final_score = ai_percentage
        threshold = 60

    final_score = max(0, min(100, final_score))
    is_ai = final_score >= threshold
    verdict_str = "🤖 ИИ-ГЕНЕРАЦИЯ" if is_ai else "🧑 ЧЕЛОВЕК"

    output = f"🎵 Трек: {track_name}\n"
    output += f"   ├─ D1: {d1:.2f} | D2: {d2:.2f} | Контраст: {contrast:.2f} | HNR: {hnr:.2f} | Rolloff STD: {rolloff_std:.1f} | Flatness: {flatness_mean:.4f} | Peak/RMS: {peak_rms_ratio:.1f}\n"
    output += (
        f"   ├─ Fakeprint STD: {fakeprint_score:.4f} | HF Cutoff: {hf_cutoff:.1f}\n"
    )
    output += f"   ⚡ ЭВРИСТИКА: {ai_percentage}% | ИТОГОВЫЙ ИНДЕКС ИИ: {final_score:.0f}%\n"
    if reasons:
        output += f"   📜 Лог проверок: {'; '.join(reasons)}\n"
    output += f"   👉 ВЕРДИКТ: {verdict_str}\n"
    output += "-" * 60

    print(output)
    if is_ai:
        run_diagnostics(file_path)
        commit()

    del y
    gc.collect()

    return is_ai
