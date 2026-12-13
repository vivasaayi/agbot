//! Copy operator-staged captures to private storage before catalog registration.
//! The operator owns the input directory and must stop writes before submission.
use crate::ingest_contract::IngestError;
use shared::drone_ingest::{copy_capture, DroneIngestManifest};
use std::{
    collections::HashSet,
    fs::{self, File},
    io::Read,
    path::{Component, Path, PathBuf},
};

fn child(root: &Path, name: &str) -> Result<PathBuf, IngestError> {
    let input = Path::new(name);
    let relative = if input.is_absolute() {
        input
            .strip_prefix(root)
            .map_err(|_| IngestError::InvalidCapture)?
    } else {
        input
    };
    let mut result = root.to_owned();
    for part in relative.components() {
        match part {
            Component::Normal(name) => result.push(name),
            _ => return Err(IngestError::InvalidCapture),
        }
        if result.is_symlink() {
            return Err(IngestError::InvalidCapture);
        }
    }
    if result == root {
        return Err(IngestError::InvalidCapture);
    }
    Ok(result)
}

fn stored_path(path: &Path) -> Result<String, IngestError> {
    path.to_str()
        .map(str::to_owned)
        .ok_or(IngestError::InvalidCapture)
}

pub(crate) async fn stage(
    root: PathBuf,
    mut manifest: DroneIngestManifest,
) -> Result<(DroneIngestManifest, tempfile::TempDir), IngestError> {
    static LIMIT: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
    let permit = LIMIT.acquire().await.map_err(|_| IngestError::Storage)?;
    tokio::task::spawn_blocking(move || {
        let _hold = permit;
        let scenes = root.join("scenes");
        if scenes.is_symlink() {
            return Err(IngestError::InvalidCapture);
        }
        let root = std::path::absolute(root).map_err(|_| IngestError::Storage)?;
        let inputs = root.join("scenes");
        let scene = child(&inputs, &manifest.scene.data_path)?;
        let storage = root.join("drone-captures");
        if storage.is_symlink() {
            return Err(IngestError::Storage);
        }
        fs::create_dir_all(&storage).map_err(|_| IngestError::Storage)?;
        let dir = tempfile::Builder::new()
            .prefix("session-")
            .tempdir_in(storage)
            .map_err(|_| IngestError::Storage)?;
        let mut files = HashSet::new();
        for (index, capture) in manifest.captures.iter_mut().enumerate() {
            let path = child(&scene, &capture.file_path)?;
            if !files.insert(path.clone()) || !path.is_file() {
                return Err(IngestError::InvalidCapture);
            }
            let file = File::open(&path).map_err(|_| IngestError::InvalidCapture)?;
            let meta = file.metadata().map_err(|_| IngestError::InvalidCapture)?;
            if !meta.is_file() || meta.len() != capture.size_bytes {
                return Err(IngestError::InvalidCapture);
            }
            let mut dest = dir.path().join(index.to_string());
            if let Some(ext) = path.extension() {
                dest.set_extension(ext);
            }
            let mut out = File::create_new(&dest).map_err(|_| IngestError::Storage)?;
            let (size, digest) =
                copy_capture(file.take(capture.size_bytes.saturating_add(1)), &mut out)
                    .map_err(|_| IngestError::Storage)?;
            if size != capture.size_bytes || digest != capture.checksum_sha256 {
                return Err(IngestError::InvalidCapture);
            }
            out.sync_all().map_err(|_| IngestError::Storage)?;
            capture.file_path = stored_path(&dest)?;
        }
        manifest.scene.data_path = stored_path(dir.path())?;
        Ok((manifest, dir))
    })
    .await
    .map_err(|_| IngestError::Storage)?
}
