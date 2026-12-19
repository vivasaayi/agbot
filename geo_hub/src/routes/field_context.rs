//! Field context keeps each device/zone and forecast coordinate independent.
use super::portal::{owned_field, PortalIdentity};
use crate::{
    error::{AppError, AppResult},
    state::AppState,
};
use axum::{
    extract::{Path, Query, State},
    http::header,
    response::IntoResponse,
    Json,
};
use chrono::{DateTime, NaiveDate, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::Row;

#[derive(Deserialize)]
pub struct Range {
    start: NaiveDate,
    end: NaiveDate,
}
#[derive(Serialize)]
struct Sample {
    metric: &'static str,
    source: String,
    at: DateTime<Utc>,
    value: f64,
    issued: Option<DateTime<Utc>>,
}
fn instant(s: &str) -> Option<DateTime<Utc>> {
    DateTime::parse_from_rfc3339(s)
        .ok()
        .map(|v| v.with_timezone(&Utc))
}
fn soil(value: f64) -> bool {
    (0.0..=100.0).contains(&value)
}
fn forecast(data: &Value, key: &str, unit: &str, valid: &str, issued: &str) -> Option<f64> {
    let v = &data[key];
    if v["unit"] != unit
        || v["source"] != "open-meteo"
        || v["valid_time"] != valid
        || v["fetched_at"] != issued
    {
        return None;
    }
    v["value"]
        .as_f64()
        .filter(|x| x.is_finite() && (unit != "mm" || *x >= 0.))
}
const LIMIT: usize = 20000;
pub async fn list(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path(field): Path<String>,
    Query(range): Query<Range>,
) -> AppResult<impl IntoResponse> {
    owned_field(&state, &identity.org_id, &field).await?;
    if !(0..=365).contains(&(range.end - range.start).num_days())
        || range.start.pred_opt().is_none()
        || range.end.succ_opt().is_none()
    {
        return Err(AppError::BadRequest("Choose up to 366 days".into()));
    }
    // Bound indexed text scans, then compare actual instants in UTC for
    // timestamps stored with local offsets.
    let start = range.start.pred_opt().unwrap().to_string();
    let end = format!("{}Z", range.end.succ_opt().unwrap());
    let now = Utc::now();
    let within =
        |t: &DateTime<Utc>| t <= &now && (range.start..=range.end).contains(&t.date_naive());
    let mut samples = Vec::new();
    let mut truncated = false;
    let weather=sqlx::query("SELECT valid_time,fetched_at,latitude,longitude,vars_json FROM weather_forecasts WHERE field_id=$1 AND valid_time BETWEEN $2 AND $3 AND source='open-meteo' ORDER BY valid_time DESC, fetched_at DESC, forecast_id LIMIT 20001")
        .bind(&field).bind(&start).bind(&end).fetch_all(&state.pool).await.map_err(anyhow::Error::from)?;
    truncated |= weather.len() > LIMIT;
    for row in weather.into_iter().take(LIMIT) {
        let valid: String = row.get("valid_time");
        let fetched: String = row.get("fetched_at");
        let Some(at) = instant(&valid).filter(within) else {
            continue;
        };
        let Some(issued) = instant(&fetched).filter(|t| *t <= at) else {
            continue;
        };
        let Ok(vars) = serde_json::from_str::<Value>(&row.get::<String, _>("vars_json")) else {
            continue;
        };
        let source = format!(
            "Open-Meteo {}, {}",
            row.get::<f64, _>("latitude"),
            row.get::<f64, _>("longitude")
        );
        for (key, unit, metric) in [
            ("temperature_celsius", "deg_c", "temperature"),
            ("precipitation_mm", "mm", "rain"),
        ] {
            if let Some(value) = forecast(&vars, key, unit, &valid, &fetched) {
                samples.push(Sample {
                    metric,
                    source: source.clone(),
                    at,
                    value,
                    issued: Some(issued),
                });
            }
        }
    }
    let moisture=sqlx::query("SELECT source,zone_ref,captured_at,value FROM water_moisture_readings WHERE field_id=$1 AND captured_at BETWEEN $2 AND $3 AND qa_flag='valid' ORDER BY captured_at DESC,reading_id LIMIT 20001")
        .bind(&field).bind(&start).bind(&end).fetch_all(&state.pool).await.map_err(anyhow::Error::from)?;
    truncated |= moisture.len() > LIMIT;
    for row in moisture.into_iter().take(LIMIT) {
        let Some(at) = instant(&row.get::<String, _>("captured_at")).filter(within) else {
            continue;
        };
        let value = row.get::<f64, _>("value");
        if soil(value) {
            let source = format!(
                "{} · zone {}",
                row.get::<String, _>("source"),
                row.get::<String, _>("zone_ref")
            );
            samples.push(Sample {
                metric: "soil",
                at,
                value,
                source,
                issued: None,
            });
        }
    }
    let probes=sqlx::query("SELECT d.device_id,p.t,p.scalar_value,p.metadata_json FROM soil_iot_devices d JOIN time_series_points p ON p.entity_ref='device:' || d.device_id WHERE d.field_id=$1 AND d.org_id=$2 AND p.metric='soil_moisture_percent' AND p.value_kind='scalar' AND p.t BETWEEN $3 AND $4 ORDER BY p.t DESC,d.device_id,p.source_ref LIMIT 20001")
        .bind(&field).bind(&identity.org_id).bind(&start).bind(&end).fetch_all(&state.pool).await.map_err(anyhow::Error::from)?;
    truncated |= probes.len() > LIMIT;
    for row in probes.into_iter().take(LIMIT) {
        let Some(at) = instant(&row.get::<String, _>("t")).filter(within) else {
            continue;
        };
        let Some(value) = row
            .get::<Option<f64>, _>("scalar_value")
            .filter(|v| soil(*v))
        else {
            continue;
        };
        let Some(meta) = row
            .get::<Option<String>, _>("metadata_json")
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        else {
            continue;
        };
        let device: String = row.get("device_id");
        if meta["field_id"] == field
            && meta["device_id"] == device
            && meta["geolocation_status"] == "located"
            && meta["excluded_from_geospatial_products"] == false
            && meta["qa_flags"] == json!([])
        {
            samples.push(Sample {
                metric: "soil",
                source: format!("Device {device}"),
                at,
                value,
                issued: None,
            });
        }
    }
    Ok((
        [(header::CACHE_CONTROL, "private, no-store")],
        Json(json!({"field_id":field,"samples":samples,"truncated":truncated})),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn invalid_units_and_quality_are_excluded() {
        let data = json!({"rain":{"unit":"mm","value":2.0,"source":"open-meteo","valid_time":"a","fetched_at":"b"}});
        assert_eq!(forecast(&data, "rain", "mm", "a", "b"), Some(2.0));
        assert_eq!(forecast(&data, "rain", "cm", "a", "b"), None);
        assert_eq!(forecast(&data, "rain", "mm", "x", "b"), None);
        assert!(!soil(101.) && !soil(f64::NAN) && soil(0.));
    }
}
