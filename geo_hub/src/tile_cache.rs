//! Disposable cache shared by both tile routes. The data root is private to
//! one appliance. Never traverse raw scenes or follow symlinks during eviction.
use std::{
    collections::BTreeSet,
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::SystemTime,
};

use crate::{error::AppResult, HubConfig};

const MAX_ENTRIES: usize = 100_000;
const DEFAULT_BYTES: u64 = 512 * 1024 * 1024;

pub(crate) struct TileCache {
    root: PathBuf,
    budget: u64,
    index: Mutex<Option<Index>>,
    renders: Arc<tokio::sync::Semaphore>,
    stripes: [Arc<tokio::sync::Mutex<()>>; 64],
}

#[derive(Default)]
struct Index {
    oldest: BTreeSet<(SystemTime, PathBuf, u64)>,
    bytes: u64,
}

impl Index {
    fn track(&mut self, path: PathBuf, size: u64, time: SystemTime) {
        self.oldest.insert((time, path, size));
        self.bytes += size;
    }

    fn trim(&mut self, root: &Path, budget: u64, count: usize) -> io::Result<()> {
        while self.bytes > budget || self.oldest.len() > count {
            let Some((_, path, size)) = self.oldest.first() else {
                break;
            };
            let file = checked_path(root, path)?;
            match fs::remove_file(&file) {
                Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
                _ => {}
            }
            // Remove only empty directories belonging to this entry.
            for dir in file.ancestors().skip(1).take_while(|p| *p != root) {
                if fs::remove_dir(dir).is_err() {
                    break;
                }
            }
            self.bytes -= size;
            self.oldest.pop_first();
        }
        Ok(())
    }

    fn scan(&mut self, root: &Path, dir: &Path, depth: usize, budget: u64) -> io::Result<()> {
        for item in fs::read_dir(dir)? {
            let item = item?;
            let path = item.path();
            let kind = item.file_type()?;
            if kind.is_dir() && depth < 4 {
                self.scan(root, &path, depth + 1, budget)?;
            } else if kind.is_file()
                && ((depth == 4
                    && path
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .is_some_and(|s| s.parse::<u32>().is_ok())
                    && path.extension().is_some_and(|e| e == "png"))
                    || (depth == 2 && item.file_name() == "stretch.json"))
            {
                let meta = item.metadata()?;
                self.track(
                    path.strip_prefix(root).unwrap().to_owned(),
                    meta.len(),
                    meta.modified()?,
                );
                self.trim(root, budget, MAX_ENTRIES)?;
            }
        }
        Ok(())
    }
}

impl TileCache {
    pub(crate) fn new(config: &HubConfig) -> Self {
        Self {
            root: config.data_root.join("tile_cache"),
            budget: config.storage.tile_cache_bytes.unwrap_or(DEFAULT_BYTES),
            index: Mutex::new(None),
            renders: Arc::new(tokio::sync::Semaphore::new(4)),
            stripes: std::array::from_fn(|_| Arc::new(tokio::sync::Mutex::new(()))),
        }
    }

    fn initialize(&self) -> io::Result<Index> {
        let mut index = Index::default();
        for name in ["catalog", "scene"] {
            let dir = self.root.join(name);
            if dir.try_exists()? && !dir.is_symlink() {
                index.scan(&self.root, &dir, 1, self.budget)?;
            }
        }
        Ok(index)
    }

    pub(crate) fn read(&self, key: &Path) -> Option<Vec<u8>> {
        if self.budget == 0 {
            return None;
        }
        let path = checked_path(&self.root, key).ok()?;
        {
            let mut guard = self.index.lock().ok()?;
            if guard.is_none() {
                *guard = Some(
                    self.initialize()
                        .map_err(|e| tracing::warn!(%e,"tile cache scan failed"))
                        .ok()?,
                );
            }
        }
        // An eviction between lookup and open is an ordinary miss.
        fs::read(path).ok()
    }

    pub(crate) fn publish(&self, key: &Path, bytes: &[u8]) {
        let size = bytes.len() as u64;
        if size > self.budget || self.budget == 0 {
            return;
        }
        if let Err(e) = self.store(key, bytes, size) {
            tracing::warn!(%e,"serving tile without caching");
        }
    }

    fn store(&self, key: &Path, bytes: &[u8], size: u64) -> io::Result<()> {
        let path = checked_path(&self.root, key)?;
        let mut guard = self
            .index
            .lock()
            .map_err(|_| io::Error::other("cache index poisoned"))?;
        let Some(index) = guard.as_mut() else {
            return Ok(());
        };
        if path.try_exists()? {
            return Ok(());
        }
        index.trim(&self.root, self.budget - size, MAX_ENTRIES - 1)?;
        let parent = path.parent().unwrap();
        fs::create_dir_all(parent)?;
        let mut file = tempfile::NamedTempFile::new_in(parent)?;
        file.write_all(bytes)?;
        file.persist(&path)?;
        index.track(key.to_owned(), size, SystemTime::now());
        Ok(())
    }

    pub(crate) async fn tile<F>(
        self: Arc<Self>,
        key: PathBuf,
        stripe: u8,
        render: F,
    ) -> AppResult<Vec<u8>>
    where
        F: FnOnce(&Self) -> AppResult<Vec<u8>> + Send + 'static,
    {
        let owner = self.clone();
        let lookup = key.clone();
        if let Some(bytes) = tokio::task::spawn_blocking(move || owner.read(&lookup))
            .await
            .map_err(anyhow::Error::from)?
        {
            return Ok(bytes);
        }
        let guard = self.stripes[stripe as usize % self.stripes.len()]
            .clone()
            .lock_owned()
            .await;
        let permit = self
            .renders
            .clone()
            .acquire_owned()
            .await
            .map_err(anyhow::Error::from)?;
        let owner = self.clone();
        // Keep permits through cancellation of the HTTP request.
        tokio::task::spawn_blocking(move || {
            let _hold = (guard, permit);
            if let Some(bytes) = owner.read(&key) {
                return Ok(bytes);
            }
            let bytes = render(&owner)?;
            owner.publish(&key, &bytes);
            Ok(bytes)
        })
        .await
        .map_err(anyhow::Error::from)?
    }
}

// All paths are generated internally from safe single components.
fn checked_path(root: &Path, key: &Path) -> io::Result<PathBuf> {
    let mut path = root.to_owned();
    for part in key.components() {
        if path.is_symlink() || !matches!(part, std::path::Component::Normal(_)) {
            return Err(io::Error::other("invalid tile cache directory"));
        }
        path.push(part);
    }
    if path.is_symlink() {
        return Err(io::Error::other("invalid tile cache file"));
    }
    Ok(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cache(tmp: &tempfile::TempDir, budget: u64) -> Arc<TileCache> {
        let mut config = HubConfig {
            data_root: tmp.path().to_owned(),
            ..Default::default()
        };
        config.storage.tile_cache_bytes = Some(budget);
        Arc::new(TileCache::new(&config))
    }

    #[tokio::test]
    async fn shared_budget_survives_restart_and_evicts_oldest() -> anyhow::Result<()> {
        let tmp = tempfile::tempdir()?;
        let first = cache(&tmp, 8);
        let a = Path::new("catalog/a/0/0/0.png");
        let b = Path::new("scene/b/0/0/0.png");
        let c = Path::new("catalog/c/0/0/0.png");
        for key in [a, b, c] {
            let bytes = first
                .clone()
                .tile(key.to_owned(), 0, |_| Ok(vec![1; 4]))
                .await?;
            assert_eq!(bytes.len(), 4);
        }
        assert!(first.read(a).is_none());
        assert_eq!(first.read(b), Some(vec![1; 4]));
        assert_eq!(first.read(c), Some(vec![1; 4]));
        let source = tmp.path().join("tile_cache/catalog/c/0/0/source.tif");
        fs::write(&source, b"original")?;
        drop(first);
        let second = cache(&tmp, 3);
        assert!(second.read(b).is_none());
        assert!(second.read(c).is_none());
        assert_eq!(fs::read(source)?, b"original");
        Ok(())
    }

    #[tokio::test]
    async fn disabled_and_unwritable_caches_serve_from_memory() -> anyhow::Result<()> {
        let tmp = tempfile::tempdir()?;
        let key = PathBuf::from("catalog/p/1/1/0.png");
        let disabled = cache(&tmp, 0);
        assert_eq!(disabled.tile(key.clone(), 0, |_| Ok(vec![1])).await?, [1]);
        let root = tmp.path().join("tile_cache");
        assert!(!root.exists());
        fs::write(&root, b"occupied")?;
        assert_eq!(cache(&tmp, 100).tile(key, 0, |_| Ok(vec![2])).await?, [2]);
        assert_eq!(fs::read(root)?, b"occupied");
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn never_follow_links_while_reclaiming_space() -> io::Result<()> {
        let tmp = tempfile::tempdir()?;
        let store = cache(&tmp, 1);
        let external = tmp.path().join("scenes/important/0/0");
        fs::create_dir_all(&external)?;
        fs::write(external.join("0.png"), b"source")?;
        fs::create_dir_all(store.root.join("catalog"))?;
        std::os::unix::fs::symlink(
            tmp.path().join("scenes/important"),
            store.root.join("catalog/linked"),
        )?;
        assert!(store.read(Path::new("catalog/other/0/0/0.png")).is_none());
        let key = Path::new("catalog/linked/0/0/0.png");
        assert!(store.read(key).is_none());
        store.publish(key, &[0]);
        assert_eq!(fs::read(external.join("0.png"))?, b"source");
        Ok(())
    }
}
