//! Open-Meteo hourly forecasts, UTC. Reject changes to the units contract.
use super::{WeatherProviderForecastPoint, WeatherProviderForecastResponse};
use chrono::{DateTime, NaiveDateTime, Utc};
use serde_json::Value;

fn decode(
    data: &Value,
    now: DateTime<Utc>,
    lat: f64,
    lon: f64,
) -> Option<WeatherProviderForecastResponse> {
    if data["utc_offset_seconds"].as_i64()? != 0
        || (data["latitude"].as_f64()? - lat).abs() > 0.5
        || (data["longitude"].as_f64()? - lon).abs() > 0.5
    {
        return None;
    }
    let units = &data["hourly_units"];
    let hourly = &data["hourly"];
    let times = hourly["time"].as_array()?;
    if units["time"] != "iso8601" || !(1..=24).contains(&times.len()) {
        return None;
    }
    let mut points = Vec::new();
    let mut previous = None;
    for (i, t) in times.iter().enumerate() {
        let time = NaiveDateTime::parse_from_str(t.as_str()?, "%Y-%m-%dT%H:%M")
            .ok()?
            .and_utc();
        if i == 0 && (time - now).num_seconds().abs() > 3600
            || previous.is_some_and(|prev| time != prev + chrono::Duration::hours(1))
        {
            return None;
        }
        previous = Some(time);
        let get = |name: &str, unit: &str| {
            if units[name] != unit || hourly[name].as_array()?.len() != times.len() {
                return None;
            }
            hourly[name][i].as_f64().filter(|v| v.is_finite())
        };
        let point = WeatherProviderForecastPoint {
            valid_time: time.to_rfc3339(),
            temperature_celsius: get("temperature_2m", "°C")?,
            wind_speed_mps: get("wind_speed_10m", "m/s")?,
            precipitation_mm: get("precipitation", "mm")?,
            humidity_percent: get("relative_humidity_2m", "%")?,
            radiation_w_m2: get("shortwave_radiation", "W/m²")?,
        };
        if point.wind_speed_mps < 0.
            || point.precipitation_mm < 0.
            || !(0.0..=100.0).contains(&point.humidity_percent)
            || point.radiation_w_m2 < 0.
        {
            return None;
        }
        points.push(point);
    }
    Some(WeatherProviderForecastResponse {
        source: "open-meteo".into(),
        fetched_at: now.to_rfc3339(),
        points,
    })
}

pub(super) async fn fetch(lat: f64, lon: f64) -> Option<WeatherProviderForecastResponse> {
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(12))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .ok()?;
    let mut response=client.get("https://api.open-meteo.com/v1/forecast")
        .query(&[("latitude",lat),("longitude",lon)])
        .query(&[("hourly","temperature_2m,wind_speed_10m,precipitation,relative_humidity_2m,shortwave_radiation"),("wind_speed_unit","ms"),("forecast_hours","24")])
        .send().await.ok()?.error_for_status().ok()?;
    let mut body = Vec::new();
    while let Some(chunk) = response.chunk().await.ok()? {
        if body.len() + chunk.len() > 65536 {
            return None;
        }
        body.extend_from_slice(&chunk);
    }
    decode(&serde_json::from_slice(&body).ok()?, Utc::now(), lat, lon)
}

#[test]
fn checks_time_coordinates_and_units() {
    let now = "2026-12-12T00:20:00Z".parse().unwrap();
    let mut data = serde_json::json!({"latitude":42,"longitude":-93,"utc_offset_seconds":0,
    "hourly_units":{"time":"iso8601","temperature_2m":"°C","wind_speed_10m":"m/s","precipitation":"mm","relative_humidity_2m":"%","shortwave_radiation":"W/m²"},
    "hourly":{"time":["2026-12-12T00:00"],"temperature_2m":[3.4],"wind_speed_10m":[8.65],"precipitation":[0],"relative_humidity_2m":[77],"shortwave_radiation":[26]}});
    assert_eq!(
        decode(&data, now, 42., -93.).unwrap().points[0].wind_speed_mps,
        8.65
    );
    assert!(decode(&data, now, 41., -93.).is_none());
    assert!(decode(&data, now + chrono::Duration::days(1), 42., -93.).is_none());
    data["hourly_units"]["wind_speed_10m"] = "km/h".into();
    assert!(decode(&data, now, 42., -93.).is_none());
}
