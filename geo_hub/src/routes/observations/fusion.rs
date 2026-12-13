//! Same-grid daily offset estimator. Version 1 uses independent days for
//! cross-validation and never interprets statistical agreement as calibration.
use super::Observation;
use serde_json::{json, Value};
use std::collections::BTreeMap;

struct Series<'a> {
    id: &'a str,
    grid: &'a str,
    resolution: f64,
    priority: u8,
    days: BTreeMap<String, Vec<&'a Observation>>,
}
fn median(mut v: Vec<f64>) -> f64 {
    v.sort_by(f64::total_cmp);
    (v[(v.len() - 1) / 2] + v[v.len() / 2]) / 2.
}
fn reading(rows: &[&Observation]) -> f64 {
    median(rows.iter().filter_map(|r| r.value).collect())
}
fn mae(d: &[f64]) -> f64 {
    d.iter().map(|v| v.abs()).sum::<f64>() / d.len() as f64
}

pub(super) fn estimate(rows: &[Observation]) -> Value {
    let mut groups = BTreeMap::new();
    for row in rows {
        let (Some(id), Some(grid), Some(resolution), Some(value)) = (
            row.source_id.as_deref(),
            row.grid_id.as_deref(),
            row.gsd_m_per_px,
            row.value,
        ) else {
            continue;
        };
        if row.status != "valid"
            || row.source == "unknown"
            || id.is_empty()
            || grid.is_empty()
            || !value.is_finite()
            || !resolution.is_finite()
            || resolution <= 0.
            || row
                .zone
                .as_ref()
                .is_some_and(|z| z.valid_fraction.unwrap_or_default() < 0.8)
        {
            continue;
        }
        let Ok(t) = chrono::DateTime::parse_from_rfc3339(&row.acquired_at) else {
            continue;
        };
        let priority = match row.source {
            "hls" => 0,
            "landsat" => 1,
            _ => 2,
        };
        let s = groups
            .entry((id, grid, resolution.to_bits()))
            .or_insert_with(|| Series {
                id,
                grid,
                resolution,
                priority,
                days: BTreeMap::new(),
            });
        s.days
            .entry(t.to_utc().date_naive().to_string())
            .or_default()
            .push(row);
    }
    let mut series: Vec<_> = groups.into_values().collect();
    series.sort_by_key(|s| (s.priority, std::cmp::Reverse(s.days.len()), s.id));
    let Some((reference, others)) = series.split_first() else {
        return json!({"version":1,"fits":[],"daily":[]});
    };
    let mut fits = Vec::new();
    let mut accepted = vec![(reference, 0.)];
    for s in others {
        let mut d = Vec::new();
        if s.grid == reference.grid && s.resolution == reference.resolution {
            for (date, items) in &s.days {
                if let Some(target) = reference.days.get(date) {
                    d.push(reading(target) - reading(items));
                }
            }
        }
        let raw = (!d.is_empty()).then(|| mae(&d));
        let offset = (d.len() >= 3).then(|| median(d.clone()));
        let held = offset.map(|_| {
            let errors: Vec<_> = d
                .iter()
                .enumerate()
                .map(|(i, value)| {
                    let mut train = d.clone();
                    train.remove(i);
                    value - median(train)
                })
                .collect();
            mae(&errors)
        });
        let ok = matches!((held,raw),(Some(h),Some(r)) if h<r || r==0.);
        if let Some(delta) = offset.filter(|_| ok) {
            accepted.push((s, delta));
        }
        fits.push(json!({"source":s.id,"grid":s.grid,"resolution":s.resolution,"pairs":d.len(),"offset":offset,"rawError":raw,"heldOutError":held,"accepted":ok}));
    }
    let mut days = BTreeMap::<&str, (Vec<f64>, Vec<&str>)>::new();
    if accepted.len() > 1 {
        for (s, delta) in accepted {
            for (day, items) in &s.days {
                let (values, ids) = days.entry(day).or_default();
                values.push(reading(items) + delta);
                ids.extend(items.iter().map(|r| r.product_id.as_str()));
            }
        }
    }
    let daily:Vec<_>=days.into_iter().map(|(day,(values,products))|json!({"day":day,"value":median(values),"products":products})).collect();
    json!({"version":1,"reference":reference.id,"grid":reference.grid,"resolution":reference.resolution,"fits":fits,"daily":daily})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn requires_three_distinct_days_on_identical_grids() {
        let mut rows = Vec::new();
        for day in [1, 1, 2, 3] {
            for (source, value) in [("hls", 0.5), ("drone", 0.25)] {
                rows.push(Observation {
                    product_id: format!("{source}-{day}"),
                    acquired_at: format!("2026-01-{day:02}T12:00:00Z"),
                    source,
                    source_id: Some(source.into()),
                    scene_id: None,
                    season_id: None,
                    gsd_m_per_px: Some(30.),
                    grid_id: Some("grid".into()),
                    confidence: None,
                    status: "valid",
                    value: Some(value),
                    zone: None,
                    path: Default::default(),
                });
            }
        }
        assert_eq!(estimate(&rows[..6])["daily"], json!([]));
        let result = estimate(&rows);
        assert_eq!(result["fits"][0]["pairs"], 3);
        assert_eq!(result["fits"][0]["heldOutError"], 0.);
        assert_eq!(result["daily"][2]["value"], 0.5);
        rows[7].grid_id = Some("other".into());
        assert_eq!(estimate(&rows)["daily"], json!([]));
    }
}
