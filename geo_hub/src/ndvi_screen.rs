//! Conservative scouting signals. Confidence describes sampling only.
use chrono::NaiveDate;
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Debug, Clone, Serialize)]
pub struct Screening {
    status: &'static str,
    confidence: &'static str,
    days: usize,
    latest_day: Option<String>,
    baseline: Option<f64>,
    latest: Option<f64>,
    delta: Option<f64>,
    threshold: Option<f64>,
    reason: &'static str,
}

fn median(mut v: Vec<f64>) -> f64 {
    v.sort_by(f64::total_cmp);
    (v[(v.len() - 1) / 2] + v[v.len() / 2]) / 2.
}

pub fn assess(samples: impl IntoIterator<Item = (NaiveDate, f64)>, today: NaiveDate) -> Screening {
    let mut days = BTreeMap::<NaiveDate, Vec<f64>>::new();
    for (day, value) in samples {
        if day <= today && (-1.0..=1.0).contains(&value) {
            days.entry(day).or_default().push(value);
        }
    }
    let mut result = Screening {
        status: "insufficient",
        confidence: "insufficient",
        days: 0,
        latest_day: None,
        baseline: None,
        latest: None,
        delta: None,
        threshold: None,
        reason: "no_valid_observation",
    };
    let Some((last, values)) = days.pop_last() else {
        return result;
    };
    let latest = median(values);
    result.latest = Some(latest);
    result.latest_day = Some(last.to_string());
    let prior: Vec<_> = days
        .into_iter()
        .filter(|(day, _)| (last - *day).num_days() <= 60)
        .map(|(_, v)| median(v))
        .collect();
    result.days = prior.len() + 1;
    if (today - last).num_days() > 21 {
        result.status = "stale";
        result.reason = "older_than_21_days";
        return result;
    }
    if prior.len() < 3 {
        result.reason = "need_three_prior_days_in_60";
        return result;
    }
    let baseline = median(prior.clone());
    let mad = median(prior.into_iter().map(|x| (x - baseline).abs()).collect());
    let threshold = (3. * 1.4826 * mad).max(0.10);
    let delta = latest - baseline;
    result.baseline = Some(baseline);
    result.delta = Some(delta);
    result.threshold = Some(threshold);
    result.confidence = match result.days {
        4..=5 => "limited",
        6..=9 => "moderate",
        _ => "high",
    };
    (result.status, result.reason) = if delta < -threshold {
        ("decline", "below_recent_band")
    } else if delta > threshold {
        ("increase", "above_recent_band")
    } else {
        ("stable", "within_recent_band")
    };
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::Duration;
    #[test]
    fn repeated_days_invalid_values_and_future_dates_do_not_inflate_confidence() {
        let now = NaiveDate::from_ymd_opt(2026, 1, 2).unwrap();
        let d = |n| now - Duration::days(n);
        let rows = [
            (now, 0.2),
            (now, 0.4),
            (d(-1), 0.9),
            (d(1), 2.),
            (d(3), f64::NAN),
            (d(61), 0.7),
        ];
        let s = assess(rows, now);
        assert_eq!(s.days, 1);
        assert_eq!(s.status, "insufficient");
        assert_eq!(assess([(d(22), 0.7)], now).status, "stale");
        assert_eq!(
            assess([(d(1), 0.2), (d(2), 0.6), (d(3), 0.8), (now, 0.3)], now).status,
            "stable"
        );
        assert_eq!(
            assess([(d(1), 0.2), (d(2), 0.2), (d(3), 0.2), (now, 0.6)], now).status,
            "increase"
        );
    }
}
