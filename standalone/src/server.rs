use crate::access::{Grant, Policy, Seats};
use crate::chart::Catalog;
use crate::ogc::{self, Error, Layer, Operation, Query, Version};
use crate::protected::IhoTestExchange;
use crate::render::{self, Map, Palette};
use axum::{
    body::Body,
    extract::{RawQuery, State},
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::get,
    Router,
};
use clap::Parser;
use std::{
    net::SocketAddr,
    path::PathBuf,
    sync::{Arc, Mutex, RwLock},
    time::Instant,
};
use tiny_skia::{IntRect, Pixmap};
use tokio::sync::Semaphore;
use url::Url;

#[derive(Parser)]
#[command(
    version,
    about = "Serve electronic navigational charts from read-only originals and process memory"
)]
struct Options {
    /// Original unencrypted S-57 exchange directory or ZIP containing base cells and updates.
    #[arg(long)]
    charts: Option<PathBuf>,
    /// Original IHO S-63 Appendix 1 v1.5 test ZIP or supported test exchange directory.
    #[arg(long, requires = "access")]
    s63_test: Option<PathBuf>,
    /// JSON access policy containing individual bearer-token hashes and grants.
    #[arg(long)]
    access: Option<PathBuf>,
    #[arg(long, default_value = "127.0.0.1:8080")]
    listen: SocketAddr,
    /// Externally reachable base URL including any reverse-proxy path prefix.
    #[arg(long)]
    public_url: Option<Url>,
    /// Budget for decoded S-57 cells in MiB. Raster buffers and catalogue memory are additional.
    #[arg(long, default_value_t=256, value_parser=clap::value_parser!(u32).range(1..=16384))]
    cache_mib: u32,
    /// Maximum parallel rendering requests. Additional requests receive 503.
    #[arg(long, default_value_t=2, value_parser=clap::value_parser!(u32).range(1..=64))]
    workers: u32,
    /// Also serve uncached WMTS 1.0.0 at /wmts.
    #[arg(long)]
    wmts: bool,
}

struct Holdings {
    plain: Option<Catalog>,
    plain_bounds: Option<[f64; 4]>,
    test: Option<IhoTestExchange>,
}
fn envelope(bounds: impl Iterator<Item = [f64; 4]>) -> Option<[f64; 4]> {
    bounds
        .map(|[w, s, e, n]| {
            if w > e {
                [-180.0, s, 180.0, n]
            } else {
                [w, s, e, n]
            }
        })
        .reduce(|a, b| {
            [
                a[0].min(b[0]),
                a[1].min(b[1]),
                a[2].max(b[2]),
                a[3].max(b[3]),
            ]
        })
}
impl Holdings {
    fn load(options: &Options) -> Result<Self, String> {
        let bytes = usize::try_from(u64::from(options.cache_mib) * 1024 * 1024)
            .map_err(|_| "cache size exceeds address space")?;
        let plain = options
            .charts
            .as_ref()
            .map(|path| Catalog::open(path, bytes))
            .transpose()?;
        let plain_bounds = plain
            .as_ref()
            .and_then(|catalog| envelope(catalog.cells().iter().map(|cell| cell.bbox)));
        let test = options
            .s63_test
            .as_deref()
            .map(IhoTestExchange::open)
            .transpose()?;
        Ok(Self {
            plain,
            plain_bounds,
            test,
        })
    }
    fn validate_policy(&self, policy: Option<&Policy>) -> Result<(), String> {
        if let Some(policy) = policy {
            let ids = self
                .test
                .as_ref()
                .map(|t| t.ids().collect::<Vec<_>>())
                .unwrap_or_default();
            policy.validate_cells(&ids)?;
        }
        Ok(())
    }
    fn layers(&self, grant: &Grant, tile: bool) -> Vec<Layer> {
        let mut layers = Vec::new();
        if let Some(bounds) = self.plain_bounds {
            layers.push(Layer {
                name: ogc::OPEN,
                title: "Electronic navigational charts",
                bounds,
            });
        }
        if let Some(test) = &self.test {
            if !tile || grant.tiles {
                if let Some(bounds) = envelope(grant.cells.iter().filter_map(|id| test.bounds(id)))
                {
                    layers.push(Layer {
                        name: ogc::TEST,
                        title: "IHO S-63 test charts",
                        bounds,
                    });
                }
            }
        }
        layers
    }
}

struct Snapshot {
    holdings: Arc<Holdings>,
    policy: Option<Arc<Policy>>,
    locked: bool,
    protected_ready: bool,
}
struct Runtime {
    live: RwLock<Arc<Snapshot>>,
    workers: Arc<Semaphore>,
    seats: Mutex<Seats>,
    base: String,
}
impl Runtime {
    fn current(&self) -> Arc<Snapshot> {
        Arc::clone(&self.live.read().unwrap_or_else(|p| p.into_inner()))
    }
    fn install(&self, snapshot: Snapshot) {
        *self.live.write().unwrap_or_else(|p| p.into_inner()) = Arc::new(snapshot);
    }
}
struct Lease {
    runtime: Arc<Runtime>,
    user: [u8; 32],
}
impl Drop for Lease {
    fn drop(&mut self) {
        self.runtime
            .seats
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .release(self.user);
    }
}
fn response(status: StatusCode, kind: &'static str, body: impl Into<Body>) -> Response {
    Response::builder()
        .status(status)
        .header(header::CONTENT_TYPE, kind)
        .header(header::CACHE_CONTROL, "private, no-store")
        .header(header::VARY, "Authorization")
        .header("x-content-type-options", "nosniff")
        .body(body.into())
        .unwrap()
}
fn unavailable() -> Response {
    let mut r = response(
        StatusCode::SERVICE_UNAVAILABLE,
        "text/plain",
        "Service temporarily unavailable. Retry this request.\n",
    );
    r.headers_mut()
        .insert(header::RETRY_AFTER, "2".parse().unwrap());
    r
}
fn ogc_error(v: Version, error: Error) -> Response {
    let kind = if v == Version::Wms111 {
        "application/vnd.ogc.se_xml"
    } else {
        "text/xml"
    };
    response(StatusCode::BAD_REQUEST, kind, error.xml(v))
}

async fn health(State(rt): State<Arc<Runtime>>) -> impl IntoResponse {
    if rt.current().locked {
        unavailable()
    } else {
        response(StatusCode::OK, "text/plain", "ready\n")
    }
}
async fn wms(
    State(rt): State<Arc<Runtime>>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    serve(rt, raw, headers, false).await
}
async fn wmts(
    State(rt): State<Arc<Runtime>>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    serve(rt, raw, headers, true).await
}
async fn serve(rt: Arc<Runtime>, raw: Option<String>, headers: HeaderMap, tile: bool) -> Response {
    let snapshot = rt.current();
    if snapshot.locked {
        return unavailable();
    }
    let mut grant = match &snapshot.policy {
        Some(policy) => match policy.authenticate(
            headers
                .get(header::AUTHORIZATION)
                .and_then(|v| v.to_str().ok()),
        ) {
            Some(grant) => grant,
            None => {
                let mut r = response(
                    StatusCode::UNAUTHORIZED,
                    "text/plain",
                    "A valid bearer credential is required.\n",
                );
                r.headers_mut().insert(
                    header::WWW_AUTHENTICATE,
                    "Bearer realm=\"ENC\"".parse().unwrap(),
                );
                return r;
            }
        },
        None => Grant::default(),
    };
    let query = match Query::parse(raw.as_deref().unwrap_or("")) {
        Ok(q) => q,
        Err(e) => return ogc_error(if tile { Version::Wmts } else { Version::Wms130 }, e),
    };
    let version = query.version(tile);
    if !snapshot.protected_ready {
        grant.cells.clear();
    }
    let layers = snapshot.holdings.layers(&grant, tile);
    match ogc::operation(&query, version) {
        Err(e) => ogc_error(version, e),
        Ok(Operation::Capabilities) => {
            let content_type = if version == Version::Wms111 {
                "application/vnd.ogc.wms_xml"
            } else {
                "text/xml"
            };
            response(
                StatusCode::OK,
                content_type,
                ogc::document(version, &layers, &rt.base),
            )
        }
        Ok(Operation::Picture {
            map,
            layers: requested,
            tile: tile_index,
        }) => {
            if requested
                .iter()
                .any(|(name, _)| !layers.iter().any(|layer| layer.name == name))
            {
                return ogc_error(
                    version,
                    Error::new(
                        if tile {
                            "InvalidParameterValue"
                        } else {
                            "LayerNotDefined"
                        },
                        if tile { "LAYER" } else { "LAYERS" },
                        "Unknown or unavailable layer",
                    ),
                );
            }
            let Ok(worker) = rt.workers.clone().try_acquire_owned() else {
                return unavailable();
            };
            let protected = requested.iter().any(|(name, _)| name == ogc::TEST);
            let lease = if protected {
                let Some(policy) = &snapshot.policy else {
                    return unavailable();
                };
                if !rt.seats.lock().unwrap_or_else(|p| p.into_inner()).acquire(
                    grant.principal,
                    policy.seats,
                    Instant::now(),
                ) {
                    return response(
                        StatusCode::TOO_MANY_REQUESTS,
                        "text/plain",
                        "All protected chart seats are in use.\n",
                    );
                }
                Some(Lease {
                    runtime: rt.clone(),
                    user: grant.principal,
                })
            } else {
                None
            };
            let holdings = snapshot.holdings.clone();
            let result = tokio::task::spawn_blocking(move || -> Result<Vec<u8>, PictureError> {
                let (_worker, _seat) = (worker, lease);
                if let Some(tile) = tile_index.filter(|t| t.zoom > 0 && requested[0].0 == ogc::OPEN)
                {
                    let (expanded, x, y) = tile.metatile(&map);
                    let image = picture(&holdings, &grant, &expanded, &requested)?;
                    return image
                        .clone_rect(IntRect::from_xywh(x as i32, y as i32, 256, 256).unwrap())
                        .ok_or_else(|| "invalid metatile crop".to_string())?
                        .encode_png()
                        .map_err(|_| "could not encode tile".into());
                }
                picture(&holdings, &grant, &map, &requested)?
                    .encode_png()
                    .map_err(|_| "could not encode map".into())
            })
            .await;
            let current = rt.current();
            if !Arc::ptr_eq(&snapshot, &current) {
                if current.locked || protected {
                    return unavailable();
                }
                if let Some(policy) = &current.policy {
                    let token = headers
                        .get(header::AUTHORIZATION)
                        .and_then(|h| h.to_str().ok());
                    if policy.authenticate(token).is_none() {
                        return unavailable();
                    }
                }
            }
            match result {
                Ok(Ok(bytes)) => response(StatusCode::OK, "image/png", bytes),
                Ok(Err(PictureError::WarningSize)) => ogc_error(
                    version,
                    Error::new(
                        "InvalidParameterValue",
                        "WIDTH",
                        "Image dimensions are too small to show all required chart warnings",
                    ),
                ),
                Ok(Err(PictureError::Data(reason))) => {
                    eprintln!("Map unavailable: {reason}");
                    response(
                        StatusCode::SERVICE_UNAVAILABLE,
                        "text/xml",
                        Error::new("NoApplicableCode", "", "Chart rendering is unavailable")
                            .xml(version),
                    )
                }
                Err(_) => unavailable(),
            }
        }
    }
}

fn intersects(view: [f64; 4], cell: [f64; 4]) -> bool {
    let [w, s, mut e, n] = view;
    if e < w {
        e += 360.0;
    }
    n >= cell[1]
        && s <= cell[3]
        && [-360.0, 0.0, 360.0]
            .iter()
            .any(|d| cell[0] + d <= e && cell[2] + d >= w)
}
enum PictureError {
    Data(String),
    WarningSize,
}
impl From<String> for PictureError {
    fn from(error: String) -> Self {
        Self::Data(error)
    }
}
impl From<&str> for PictureError {
    fn from(error: &str) -> Self {
        Self::Data(error.to_owned())
    }
}

fn picture(
    holdings: &Holdings,
    grant: &Grant,
    map: &Map,
    layers: &[(String, Palette)],
) -> Result<Pixmap, PictureError> {
    let bbox = map.geographic_bounds();
    let mut warnings = Vec::new();
    let mut canvas = render::Canvas::new(map)?;
    for (name, palette) in layers {
        let mut view = map.clone();
        view.palette = *palette;
        if name == ogc::OPEN {
            holdings
                .plain
                .as_ref()
                .ok_or("unavailable chart collection")?
                .visit(bbox, map.scale(), |cell| canvas.draw(&view, cell))?;
        } else {
            let test = holdings.test.as_ref().ok_or("unavailable test exchange")?;
            let mut cells = Vec::new();
            for id in &grant.cells {
                if test.bounds(id).is_some_and(|b| intersects(bbox, b)) {
                    cells.push(test.decode(id)?);
                    for text in test.warnings(id) {
                        if !warnings.contains(&text) {
                            warnings.push(text);
                        }
                    }
                }
            }
            cells.sort_by(|a, b| {
                b.meta
                    .scale
                    .cmp(&a.meta.scale)
                    .then_with(|| a.meta.id.cmp(&b.meta.id))
            });
            for cell in &cells {
                canvas.draw(&view, cell)?;
            }
        }
    }
    canvas
        .finish(&warnings)
        .map_err(|_| PictureError::WarningSize)
}

fn read_policy(options: &Options) -> Result<Option<Arc<Policy>>, String> {
    options
        .access
        .as_deref()
        .map(|p| Policy::read(p).map(Arc::new))
        .transpose()
}

fn reload(rt: &Runtime, options: &Options) -> Result<(), String> {
    let previous = rt.current();
    let policy = match read_policy(options) {
        Ok(p) => p,
        Err(e) => {
            rt.install(Snapshot {
                holdings: previous.holdings.clone(),
                policy: None,
                locked: true,
                protected_ready: false,
            });
            return Err(e);
        }
    };
    rt.install(Snapshot {
        holdings: previous.holdings.clone(),
        policy: policy.clone(),
        locked: false,
        protected_ready: false,
    });
    let holdings = Arc::new(Holdings::load(options)?);
    holdings.validate_policy(policy.as_deref())?;
    rt.install(Snapshot {
        holdings,
        policy,
        locked: false,
        protected_ready: true,
    });
    Ok(())
}

pub async fn run() -> Result<(), String> {
    let options = Arc::new(Options::parse());
    if options.charts.is_none() && options.s63_test.is_none() {
        return Err("supply --charts or --s63-test".into());
    }
    let holdings = Arc::new(Holdings::load(&options)?);
    let policy = read_policy(&options)?;
    holdings.validate_policy(policy.as_deref())?;
    let listener = tokio::net::TcpListener::bind(options.listen)
        .await
        .map_err(|e| e.to_string())?;
    let addr = listener.local_addr().map_err(|e| e.to_string())?;
    let mut base = options
        .public_url
        .clone()
        .unwrap_or(Url::parse(&format!("http://{addr}/")).map_err(|e| e.to_string())?);
    if !matches!(base.scheme(), "http" | "https")
        || base.query().is_some()
        || base.fragment().is_some()
        || !base.username().is_empty()
        || base.password().is_some()
    {
        return Err(
            "--public-url must be an http(s) base URL without credentials, query or fragment"
                .into(),
        );
    }
    if !base.path().ends_with('/') {
        let path = format!("{}/", base.path());
        base.set_path(&path);
    }
    let runtime = Arc::new(Runtime {
        live: RwLock::new(Arc::new(Snapshot {
            holdings,
            policy,
            locked: false,
            protected_ready: true,
        })),
        workers: Arc::new(Semaphore::new(options.workers as usize)),
        seats: Mutex::default(),
        base: base.into(),
    });
    let mut router = Router::new()
        .route("/wms", get(wms))
        .route("/healthz", get(health));
    if options.wmts {
        router = router.route("/wmts", get(wmts));
    }
    #[cfg(unix)]
    {
        let mut hup = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::hangup())
            .map_err(|e| e.to_string())?;
        let (rt, opts) = (runtime.clone(), options.clone());
        tokio::spawn(async move {
            while hup.recv().await.is_some() {
                let (rt, opts) = (rt.clone(), opts.clone());
                match tokio::task::spawn_blocking(move || reload(&rt, &opts)).await {
                    Ok(Ok(())) => eprintln!("Chart catalogue reloaded"),
                    Ok(Err(e)) => eprintln!("Reload failed: {e}"),
                    Err(_) => eprintln!("Reload interrupted"),
                }
            }
        });
    }
    eprintln!("Listening on {addr}");
    axum::serve(listener, router.with_state(runtime))
        .await
        .map_err(|e| e.to_string())
}
