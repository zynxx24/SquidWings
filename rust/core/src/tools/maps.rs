//! Places and routes for the maps tools: what a person asks for ("restoran", "apotek terdekat") as an
//! OpenStreetMap search, the places and roads the public map services answer with, and the links that
//! open the same thing in Google Maps. The requests themselves stay in Python (tools/toolbox/_net.py
//! and its host allowlist); everything done with the answers happens here.

use crate::value::{Fail, Value};
use serde_json::Value as Json;
use std::collections::{HashMap, HashSet};

const EARTH_KM: f64 = 6371.0088;
/// Two results with the same name this close together are one place mapped twice (node and building).
const SAME_PLACE_KM: f64 = 0.06;
/// Steps a route card lists; a longer trip is better followed in Google Maps.
const MAX_STEPS: usize = 60;
/// Points a route line keeps after simplifying: enough for a phone screen, small enough to store per chat.
const MAX_LINE_POINTS: usize = 1500;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Point {
    pub lat: f64,
    pub lon: f64,
}

impl Point {
    pub fn new(lat: f64, lon: f64) -> Result<Point, Fail> {
        if !(-90.0..=90.0).contains(&lat) || !(-180.0..=180.0).contains(&lon) {
            return Err(format!("({lat}, {lon}) is outside valid coordinates"));
        }
        Ok(Point { lat, lon })
    }

    fn pair(self) -> Value {
        Value::List(vec![Value::Float(round6(self.lat)), Value::Float(round6(self.lon))])
    }

    fn text(self) -> String {
        format!("{:.6},{:.6}", self.lat, self.lon)
    }
}

/// Great-circle distance in kilometres.
pub fn haversine_km(a: Point, b: Point) -> f64 {
    let (la1, la2) = (a.lat.to_radians(), b.lat.to_radians());
    let dlat = la2 - la1;
    let dlon = (b.lon - a.lon).to_radians();
    let h = (dlat / 2.0).sin().powi(2) + la1.cos() * la2.cos() * (dlon / 2.0).sin().powi(2);
    2.0 * EARTH_KM * h.sqrt().min(1.0).asin()
}

fn round6(x: f64) -> f64 {
    (x * 1e6).round() / 1e6
}

fn round3(x: f64) -> f64 {
    (x * 1e3).round() / 1e3
}

// ── What kind of place ────────────────────────────────────────────────────────

/// A kind of place a person asks for, as OpenStreetMap tags.
pub struct Kind {
    pub key: &'static str,
    /// What the card calls it, in Indonesian.
    pub label: &'static str,
    /// The Overpass tag filter.
    pub overpass: &'static str,
    /// The same tags as Photon's `osm_tag` values (key:value), for when Overpass is busy.
    pub photon: &'static [&'static str],
    /// Words people use for it; the key itself always works too.
    pub aliases: &'static [&'static str],
}

pub const KINDS: &[Kind] = &[
    Kind {
        key: "restaurant",
        label: "Restoran",
        overpass: r#"["amenity"="restaurant"]"#,
        photon: &["amenity:restaurant"],
        aliases: &["restoran", "resto", "rumah makan", "restaurants"],
    },
    Kind {
        key: "food",
        label: "Tempat makan",
        overpass: r#"["amenity"~"^(restaurant|fast_food|food_court|cafe)$"]"#,
        photon: &["amenity:restaurant", "amenity:fast_food", "amenity:food_court", "amenity:cafe"],
        aliases: &["tempat makan", "makan", "makanan", "kuliner", "warung", "warung makan", "eat", "eatery"],
    },
    Kind {
        key: "cafe",
        label: "Kafe",
        overpass: r#"["amenity"="cafe"]"#,
        photon: &["amenity:cafe"],
        aliases: &["kafe", "kopi", "kedai kopi", "coffee", "coffee shop", "coffeeshop", "warkop"],
    },
    Kind {
        key: "fast_food",
        label: "Makanan cepat saji",
        overpass: r#"["amenity"="fast_food"]"#,
        photon: &["amenity:fast_food"],
        aliases: &["fast food", "cepat saji", "fastfood"],
    },
    Kind {
        key: "hospital",
        label: "Rumah sakit",
        overpass: r#"["amenity"="hospital"]"#,
        photon: &["amenity:hospital"],
        aliases: &["rumah sakit", "rs", "rsud", "igd", "ugd"],
    },
    Kind {
        key: "clinic",
        label: "Klinik",
        overpass: r#"["amenity"~"^(clinic|doctors)$"]"#,
        photon: &["amenity:clinic", "amenity:doctors"],
        aliases: &["klinik", "puskesmas", "dokter", "doctor", "doctors"],
    },
    Kind {
        key: "dentist",
        label: "Dokter gigi",
        overpass: r#"["amenity"="dentist"]"#,
        photon: &["amenity:dentist"],
        aliases: &["dokter gigi", "klinik gigi"],
    },
    Kind {
        key: "pharmacy",
        label: "Apotek",
        overpass: r#"["amenity"="pharmacy"]"#,
        photon: &["amenity:pharmacy"],
        aliases: &["apotek", "apotik", "farmasi", "drugstore", "toko obat"],
    },
    Kind {
        key: "school",
        label: "Sekolah",
        overpass: r#"["amenity"="school"]"#,
        photon: &["amenity:school"],
        aliases: &["sekolah", "sd", "smp", "sma", "smk"],
    },
    Kind {
        key: "university",
        label: "Kampus",
        overpass: r#"["amenity"="university"]"#,
        photon: &["amenity:university"],
        aliases: &["kampus", "universitas", "kuliah"],
    },
    Kind {
        key: "mosque",
        label: "Masjid",
        overpass: r#"["amenity"="place_of_worship"]["religion"="muslim"]"#,
        photon: &["amenity:place_of_worship"],
        aliases: &["masjid", "musala", "musholla", "mushola", "langgar"],
    },
    Kind {
        key: "church",
        label: "Gereja",
        overpass: r#"["amenity"="place_of_worship"]["religion"="christian"]"#,
        photon: &["amenity:place_of_worship"],
        aliases: &["gereja"],
    },
    Kind {
        key: "temple",
        label: "Pura",
        overpass: r#"["amenity"="place_of_worship"]["religion"="hindu"]"#,
        photon: &["amenity:place_of_worship"],
        aliases: &["pura"],
    },
    Kind {
        key: "atm",
        label: "ATM",
        overpass: r#"["amenity"="atm"]"#,
        photon: &["amenity:atm"],
        aliases: &["anjungan tunai"],
    },
    Kind { key: "bank", label: "Bank", overpass: r#"["amenity"="bank"]"#, photon: &["amenity:bank"], aliases: &[] },
    Kind {
        key: "fuel",
        label: "SPBU",
        overpass: r#"["amenity"="fuel"]"#,
        photon: &["amenity:fuel"],
        aliases: &["spbu", "pom bensin", "pom", "bensin", "pertamina", "gas station", "petrol"],
    },
    Kind {
        key: "charging",
        label: "Pengisian kendaraan listrik",
        overpass: r#"["amenity"="charging_station"]"#,
        photon: &["amenity:charging_station"],
        aliases: &["spklu", "charging station", "cas mobil listrik"],
    },
    Kind {
        key: "parking",
        label: "Parkir",
        overpass: r#"["amenity"="parking"]"#,
        photon: &["amenity:parking"],
        aliases: &["parkir", "parkiran"],
    },
    Kind {
        key: "police",
        label: "Kantor polisi",
        overpass: r#"["amenity"="police"]"#,
        photon: &["amenity:police"],
        aliases: &["polisi", "polsek", "polres", "kantor polisi"],
    },
    Kind {
        key: "hotel",
        label: "Penginapan",
        overpass: r#"["tourism"~"^(hotel|guest_house|hostel|motel)$"]"#,
        photon: &["tourism:hotel", "tourism:guest_house", "tourism:hostel", "tourism:motel"],
        aliases: &["penginapan", "losmen", "homestay", "guest house", "hostel", "motel"],
    },
    Kind {
        key: "supermarket",
        label: "Supermarket",
        overpass: r#"["shop"~"^(supermarket|convenience)$"]"#,
        photon: &["shop:supermarket", "shop:convenience"],
        aliases: &["minimarket", "swalayan", "indomaret", "alfamart", "toserba", "convenience"],
    },
    Kind {
        key: "market",
        label: "Pasar",
        overpass: r#"["amenity"="marketplace"]"#,
        photon: &["amenity:marketplace"],
        aliases: &["pasar", "pasar tradisional"],
    },
    Kind {
        key: "park",
        label: "Taman",
        overpass: r#"["leisure"="park"]"#,
        photon: &["leisure:park"],
        aliases: &["taman"],
    },
    Kind {
        key: "beach",
        label: "Pantai",
        overpass: r#"["natural"="beach"]"#,
        photon: &["natural:beach"],
        aliases: &["pantai"],
    },
    Kind {
        key: "attraction",
        label: "Tempat wisata",
        overpass: r#"["tourism"~"^(attraction|viewpoint|museum|theme_park|zoo)$"]"#,
        photon: &["tourism:attraction", "tourism:viewpoint", "tourism:museum", "tourism:theme_park", "tourism:zoo"],
        aliases: &["wisata", "tempat wisata", "objek wisata", "museum", "tourist attraction"],
    },
    Kind {
        key: "toilets",
        label: "Toilet umum",
        overpass: r#"["amenity"="toilets"]"#,
        photon: &["amenity:toilets"],
        aliases: &["toilet", "wc", "kamar mandi umum"],
    },
    Kind {
        key: "bus_stop",
        label: "Halte",
        overpass: r#"["highway"="bus_stop"]"#,
        photon: &["highway:bus_stop"],
        aliases: &["halte", "halte bus", "bus stop"],
    },
    Kind {
        key: "train_station",
        label: "Stasiun",
        overpass: r#"["railway"="station"]"#,
        photon: &["railway:station"],
        aliases: &["stasiun", "stasiun kereta", "station"],
    },
    Kind {
        key: "gym",
        label: "Tempat gym",
        overpass: r#"["leisure"="fitness_centre"]"#,
        photon: &["leisure:fitness_centre"],
        aliases: &["fitness", "pusat kebugaran"],
    },
    Kind {
        key: "laundry",
        label: "Laundry",
        overpass: r#"["shop"~"^(laundry|dry_cleaning)$"]"#,
        photon: &["shop:laundry", "shop:dry_cleaning"],
        aliases: &["binatu", "londri"],
    },
    Kind {
        key: "barber",
        label: "Salon dan pangkas rambut",
        overpass: r#"["shop"~"^(hairdresser|barber|beauty)$"]"#,
        photon: &["shop:hairdresser", "shop:beauty"],
        aliases: &["salon", "pangkas rambut", "barbershop", "potong rambut"],
    },
    Kind {
        key: "car_repair",
        label: "Bengkel",
        overpass: r#"["shop"~"^(car_repair|motorcycle_repair|tyres)$"]"#,
        photon: &["shop:car_repair", "shop:motorcycle_repair", "shop:tyres"],
        aliases: &["bengkel", "bengkel motor", "bengkel mobil", "tambal ban", "servis motor"],
    },
];

/// Words around a kind that say nothing about which kind it is.
const FILLER: &[&str] = &[
    "terdekat",
    "dekat sini",
    "di dekat",
    "dekat",
    "sekitar sini",
    "sekitar",
    "nearby",
    "near me",
    "nearest",
    "cari",
    "carikan",
    "yang",
    "di",
];

fn plain(text: &str) -> String {
    let mut out = text.trim().to_lowercase().replace(['_', '-'], " ");
    for word in FILLER {
        let padded = format!(" {out} ");
        out = padded.replace(&format!(" {word} "), " ").trim().to_string();
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// The kind a person means, or None when it is not one OpenStreetMap tags (then search by name).
pub fn kind(text: &str) -> Option<&'static Kind> {
    let wanted = plain(text);
    if wanted.is_empty() {
        return None;
    }
    let singular = wanted.strip_suffix('s').unwrap_or(&wanted);
    KINDS.iter().find(|k| {
        let key = k.key.replace('_', " ");
        key == wanted || key == singular || k.aliases.contains(&wanted.as_str())
    })
}

pub fn kind_by_key(key: &str) -> Option<&'static Kind> {
    KINDS.iter().find(|k| k.key == key)
}

/// An Overpass query for every place of a kind within `radius_m` metres of a point.
pub fn overpass_query(kind: &Kind, at: Point, radius_m: u32) -> String {
    format!("[out:json][timeout:9];nwr{}(around:{radius_m},{},{});out center 200;", kind.overpass, at.lat, at.lon)
}

/// Up to four words to search Photon with: what was said, the English key, and the common Indonesian
/// names, since Photon only finds a place whose name or English label holds the word.
pub fn photon_words(kind: &Kind, said: &str) -> Vec<String> {
    let mut words: Vec<String> = Vec::new();
    let candidates = [plain(said), kind.key.replace('_', " "), kind.label.to_lowercase()];
    for word in candidates.into_iter().chain(kind.aliases.iter().take(2).map(|a| a.to_string())) {
        if !word.is_empty() && !words.contains(&word) && words.len() < 4 {
            words.push(word);
        }
    }
    words
}

/// The card's word for an OpenStreetMap tag (key, value), when one of the kinds knows it.
fn label_of(key: &str, value: &str) -> Option<&'static str> {
    let is = |tag: &str| {
        tag.len() == key.len() + 1 + value.len()
            && tag.starts_with(key)
            && tag.ends_with(value)
            && tag.as_bytes()[key.len()] == b':'
    };
    KINDS.iter().find(|k| k.photon.len() == 1 && is(k.photon[0])).map(|k| k.label).or(match (key, value) {
        ("amenity", "food_court") => Some("Pujasera"),
        ("amenity", "doctors") => Some("Dokter"),
        ("shop", "convenience") => Some("Minimarket"),
        ("tourism", "guest_house") => Some("Guest house"),
        ("tourism", "viewpoint") => Some("Tempat pemandangan"),
        ("tourism", "museum") => Some("Museum"),
        ("shop", "motorcycle_repair") => Some("Bengkel motor"),
        ("shop", "tyres") => Some("Tambal ban"),
        _ => None,
    })
}

// ── Places ────────────────────────────────────────────────────────────────────

#[derive(Clone, Debug, PartialEq)]
pub struct Place {
    pub name: String,
    /// False when the map has no name for it and the card shows the kind instead.
    pub named: bool,
    pub category: String,
    pub at: Point,
    pub distance_km: Option<f64>,
    pub address: Option<String>,
    pub opening_hours: Option<String>,
    pub cuisine: Option<String>,
    pub website: Option<String>,
    /// "node/123", "way/45": the place on openstreetmap.org.
    pub osm: Option<String>,
}

impl Place {
    pub fn to_value(&self) -> Value {
        let mut pairs: Vec<(&str, Value)> = vec![
            ("name", Value::str(&self.name)),
            ("category", Value::str(&self.category)),
            ("lat", Value::Float(round6(self.at.lat))),
            ("lon", Value::Float(round6(self.at.lon))),
        ];
        if let Some(d) = self.distance_km {
            pairs.push(("distance_km", Value::Float(round3(d))));
            pairs.push(("distance", Value::str(distance_text(d * 1000.0))));
        }
        for (key, value) in [
            ("address", &self.address),
            ("opening_hours", &self.opening_hours),
            ("cuisine", &self.cuisine),
            ("website", &self.website),
        ] {
            if let Some(v) = value {
                pairs.push((key, Value::str(v)));
            }
        }
        pairs.push(("google_maps", Value::str(place_url(self.at))));
        if let Some(osm) = &self.osm {
            pairs.push(("osm", Value::str(format!("https://www.openstreetmap.org/{osm}"))));
        }
        Value::map(pairs)
    }
}

fn text_of(value: Option<&Json>) -> Option<String> {
    let text = value?.as_str()?.trim();
    (!text.is_empty()).then(|| text.to_string())
}

fn join_parts(parts: &[Option<String>]) -> Option<String> {
    let mut seen: Vec<&str> = Vec::new();
    for part in parts.iter().flatten() {
        if !seen.iter().any(|s| s.eq_ignore_ascii_case(part)) {
            seen.push(part);
        }
    }
    (!seen.is_empty()).then(|| seen.join(", "))
}

fn parse(json: &str, service: &str) -> Result<Json, Fail> {
    serde_json::from_str(json).map_err(|_| format!("{service} did not return JSON"))
}

fn tidy_list(value: &str) -> String {
    value.split(';').map(|v| v.trim().replace('_', " ")).filter(|v| !v.is_empty()).collect::<Vec<_>>().join(", ")
}

/// Places from an Overpass answer, with their distance from `at`.
pub fn from_overpass(json: &str, at: Point, kind: &Kind) -> Result<Vec<Place>, Fail> {
    let data = parse(json, "Overpass")?;
    let mut out = Vec::new();
    for el in data.get("elements").and_then(Json::as_array).into_iter().flatten() {
        let centre = el.get("center");
        let coord = |key: &str| el.get(key).or_else(|| centre.and_then(|c| c.get(key))).and_then(Json::as_f64);
        let (Some(lat), Some(lon)) = (coord("lat"), coord("lon")) else { continue };
        let Ok(point) = Point::new(lat, lon) else { continue };
        let tags = el.get("tags");
        let tag = |key: &str| text_of(tags.and_then(|t| t.get(key)));
        let name = tag("name").or_else(|| tag("brand"));
        let category = ["amenity", "shop", "tourism", "leisure"]
            .iter()
            .find_map(|key| tags.and_then(|t| t.get(*key)).and_then(Json::as_str).and_then(|v| label_of(key, v)))
            .unwrap_or(kind.label);
        let street = join_parts(&[tag("addr:street"), tag("addr:housenumber")]).map(|s| s.replace(", ", " "));
        let address = join_parts(&[
            street,
            tag("addr:village").or_else(|| tag("addr:suburb")),
            tag("addr:city").or_else(|| tag("addr:district")),
        ]);
        let osm = match (el.get("type").and_then(Json::as_str), el.get("id").and_then(Json::as_i64)) {
            (Some(kind), Some(id)) => Some(format!("{kind}/{id}")),
            _ => None,
        };
        out.push(Place {
            named: name.is_some(),
            name: name.unwrap_or_else(|| format!("{category} tanpa nama")),
            category: category.to_string(),
            at: point,
            distance_km: Some(haversine_km(at, point)),
            address,
            opening_hours: tag("opening_hours"),
            cuisine: tag("cuisine").map(|c| tidy_list(&c)),
            website: tag("website").or_else(|| tag("contact:website")).filter(|w| w.starts_with("http")),
            osm,
        });
    }
    Ok(out)
}

/// Places from a Photon answer (OpenStreetMap search by words), measured from `at` when there is one.
pub fn from_photon(json: &str, at: Option<Point>) -> Result<Vec<Place>, Fail> {
    let data = parse(json, "Photon")?;
    let mut out = Vec::new();
    for feature in data.get("features").and_then(Json::as_array).into_iter().flatten() {
        let props = feature.get("properties");
        let prop = |key: &str| text_of(props.and_then(|p| p.get(key)));
        let Some(name) = prop("name") else { continue };
        let coords = feature.get("geometry").and_then(|g| g.get("coordinates")).and_then(Json::as_array);
        let Some([lon, lat]) = coords.map(|c| c.as_slice()) else { continue };
        let (Some(lon), Some(lat)) = (lon.as_f64(), lat.as_f64()) else { continue };
        let Ok(point) = Point::new(lat, lon) else { continue };
        let (key, value) = (prop("osm_key").unwrap_or_default(), prop("osm_value").unwrap_or_default());
        let category =
            label_of(&key, &value).map(str::to_string).unwrap_or_else(|| capitalise(&value.replace('_', " ")));
        let street = join_parts(&[prop("street"), prop("housenumber")]).map(|s| s.replace(", ", " "));
        let address = join_parts(&[
            street,
            prop("district").or_else(|| prop("locality")),
            prop("city").or_else(|| prop("county")),
            prop("state"),
        ]);
        let osm_type = match prop("osm_type").as_deref() {
            Some("N") => Some("node"),
            Some("W") => Some("way"),
            Some("R") => Some("relation"),
            _ => None,
        };
        let osm_id = props.and_then(|p| p.get("osm_id")).and_then(Json::as_i64);
        out.push(Place {
            name,
            named: true,
            category,
            at: point,
            distance_km: at.map(|a| haversine_km(a, point)),
            address,
            opening_hours: None,
            cuisine: None,
            website: None,
            osm: osm_type.zip(osm_id).map(|(t, id)| format!("{t}/{id}")),
        });
    }
    Ok(out)
}

fn capitalise(text: &str) -> String {
    let mut chars = text.chars();
    chars.next().map(|c| c.to_uppercase().chain(chars).collect()).unwrap_or_default()
}

/// What a search shows: the nearest named places within `radius_km` (places without a name only fill up
/// the rest), the same place mapped twice counted once. When nothing is inside the radius, the five
/// nearest found. Also how many were inside.
pub fn nearest(mut places: Vec<Place>, radius_km: Option<f64>, limit: usize) -> (Vec<Place>, usize) {
    places.sort_by(|a, b| {
        let d = |p: &Place| p.distance_km.unwrap_or(f64::INFINITY);
        d(a).total_cmp(&d(b)).then_with(|| a.name.cmp(&b.name))
    });
    // Twins: the same name close by, or the very same spot. Looked up by name and by spot, not pairwise.
    let mut by_name: HashMap<String, Vec<Point>> = HashMap::new();
    let mut spots: HashSet<(i64, i64)> = HashSet::new();
    let mut unique: Vec<Place> = Vec::with_capacity(places.len());
    for place in places {
        let spot = ((place.at.lat * 1e5).round() as i64, (place.at.lon * 1e5).round() as i64);
        let name = place.name.to_lowercase();
        let near_twin =
            by_name.get(&name).is_some_and(|seen| seen.iter().any(|p| haversine_km(*p, place.at) < SAME_PLACE_KM));
        if near_twin || !spots.insert(spot) {
            continue;
        }
        by_name.entry(name).or_default().push(place.at);
        unique.push(place);
    }
    let inside: Vec<Place> = match radius_km {
        Some(r) => unique.iter().filter(|p| p.distance_km.is_some_and(|d| d <= r)).cloned().collect(),
        None => unique.clone(),
    };
    let count = inside.len();
    if inside.is_empty() {
        return (unique.into_iter().take(limit.min(5)).collect(), 0);
    }
    let (named, unnamed): (Vec<Place>, Vec<Place>) = inside.into_iter().partition(|p| p.named);
    (named.into_iter().chain(unnamed).take(limit).collect(), count)
}

// ── Routes ────────────────────────────────────────────────────────────────────

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Mode {
    Car,
    Motorbike,
    Bicycle,
    Walk,
}

impl Mode {
    pub fn parse(text: &str) -> Result<Mode, Fail> {
        Ok(match plain(text).as_str() {
            "" | "driving" | "drive" | "car" | "mobil" | "mengemudi" => Mode::Car,
            "motorbike" | "motorcycle" | "motor" | "two wheeler" | "sepeda motor" => Mode::Motorbike,
            "bicycling" | "bicycle" | "bike" | "cycling" | "sepeda" | "gowes" => Mode::Bicycle,
            "walking" | "walk" | "foot" | "jalan kaki" | "jalan" | "kaki" => Mode::Walk,
            other => {
                return Err(format!("unknown travel mode '{other}'; use driving, motorbike, bicycling or walking"));
            }
        })
    }

    pub fn key(self) -> &'static str {
        match self {
            Mode::Car => "driving",
            Mode::Motorbike => "motorbike",
            Mode::Bicycle => "bicycling",
            Mode::Walk => "walking",
        }
    }

    pub fn label(self) -> &'static str {
        match self {
            Mode::Car => "Mobil",
            Mode::Motorbike => "Motor",
            Mode::Bicycle => "Sepeda",
            Mode::Walk => "Jalan kaki",
        }
    }

    /// The FOSSGIS OSRM profile (routing.openstreetmap.de). Motorbikes ride the car network.
    fn profile(self) -> &'static str {
        match self {
            Mode::Car | Mode::Motorbike => "routed-car",
            Mode::Bicycle => "routed-bike",
            Mode::Walk => "routed-foot",
        }
    }

    fn google(self) -> &'static str {
        match self {
            Mode::Car => "driving",
            Mode::Motorbike => "two-wheeler",
            Mode::Bicycle => "bicycling",
            Mode::Walk => "walking",
        }
    }

    /// The travel mode number inside a Google Maps embed link (0 drive, 1 bicycle, 2 walk).
    fn embed(self) -> u8 {
        match self {
            Mode::Car | Mode::Motorbike => 0,
            Mode::Bicycle => 1,
            Mode::Walk => 2,
        }
    }
}

/// The request path for a route from `from` to `to` on routing.openstreetmap.de.
pub fn route_path(mode: Mode, from: Point, to: Point) -> String {
    format!("/{}/route/v1/driving/{:.6},{:.6};{:.6},{:.6}", mode.profile(), from.lon, from.lat, to.lon, to.lat)
}

#[derive(Clone, Debug, PartialEq)]
pub struct Step {
    pub text: String,
    pub distance_m: f64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Route {
    pub distance_m: f64,
    pub duration_s: f64,
    pub line: Vec<Point>,
    pub steps: Vec<Step>,
}

/// The first route of an OSRM answer, its line simplified and its steps in Indonesian.
pub fn from_osrm(json: &str) -> Result<Route, Fail> {
    let data = parse(json, "the router")?;
    let code = data.get("code").and_then(Json::as_str).unwrap_or("");
    if code != "Ok" {
        let why = data.get("message").and_then(Json::as_str).unwrap_or(code);
        return Err(format!("no road route between these points ({why})"));
    }
    let route = data.get("routes").and_then(|r| r.get(0)).ok_or("the router returned no route")?;
    let number = |v: Option<&Json>| v.and_then(Json::as_f64).unwrap_or(0.0);
    let coords = route.get("geometry").and_then(|g| g.get("coordinates")).and_then(Json::as_array);
    let line: Vec<Point> = coords
        .into_iter()
        .flatten()
        .filter_map(|c| {
            let pair = c.as_array()?;
            Point::new(pair.get(1)?.as_f64()?, pair.first()?.as_f64()?).ok()
        })
        .collect();
    let mut steps = Vec::new();
    for leg in route.get("legs").and_then(Json::as_array).into_iter().flatten() {
        for step in leg.get("steps").and_then(Json::as_array).into_iter().flatten() {
            let maneuver = step.get("maneuver");
            let field = |key: &str| maneuver.and_then(|m| m.get(key)).and_then(Json::as_str).unwrap_or("");
            let exit = maneuver.and_then(|m| m.get("exit")).and_then(Json::as_u64);
            let name = step.get("name").and_then(Json::as_str).unwrap_or("").trim();
            let distance = number(step.get("distance"));
            let kind = field("type");
            if kind != "arrive" && kind != "depart" && distance < 1.0 {
                continue;
            }
            steps.push(Step { text: step_text(kind, field("modifier"), name, exit), distance_m: distance });
        }
    }
    if steps.len() > MAX_STEPS {
        let arrive = steps.pop();
        steps.truncate(MAX_STEPS - 1);
        steps.extend(arrive);
    }
    Ok(Route {
        distance_m: number(route.get("distance")),
        duration_s: number(route.get("duration")),
        line: simplify(&line, MAX_LINE_POINTS),
        steps,
    })
}

fn turn(modifier: &str) -> &'static str {
    match modifier {
        "right" => "Belok kanan",
        "left" => "Belok kiri",
        "slight right" => "Agak ke kanan",
        "slight left" => "Agak ke kiri",
        "sharp right" => "Belok tajam ke kanan",
        "sharp left" => "Belok tajam ke kiri",
        "uturn" => "Putar balik",
        _ => "Lurus",
    }
}

/// One OSRM maneuver as a person would say it.
pub fn step_text(kind: &str, modifier: &str, name: &str, exit: Option<u64>) -> String {
    let onto = |text: &str| if name.is_empty() { text.to_string() } else { format!("{text} ke {name}") };
    match kind {
        "depart" => {
            if name.is_empty() {
                "Mulai jalan".into()
            } else {
                format!("Mulai dari {name}")
            }
        }
        "arrive" => "Sampai di tujuan".into(),
        "continue" | "new name" => {
            if modifier.contains("right") || modifier.contains("left") || modifier == "uturn" {
                onto(turn(modifier))
            } else if name.is_empty() {
                "Lurus terus".into()
            } else {
                format!("Lurus terus di {name}")
            }
        }
        "roundabout" | "rotary" => {
            let take = exit.map_or("Masuk bundaran".to_string(), |n| format!("Di bundaran, ambil jalan keluar ke-{n}"));
            onto(&take)
        }
        "exit roundabout" | "exit rotary" => onto("Keluar dari bundaran"),
        "roundabout turn" => onto(&format!("Di bundaran kecil, {}", turn(modifier).to_lowercase())),
        "merge" => onto("Bergabung"),
        "on ramp" => onto("Masuk jalur"),
        "off ramp" => onto("Keluar jalur"),
        "fork" => onto(if modifier.contains("left") { "Ambil cabang kiri" } else { "Ambil cabang kanan" }),
        "end of road" => onto(&format!("Di ujung jalan, {}", turn(modifier).to_lowercase())),
        _ => onto(turn(modifier)),
    }
}

/// Douglas–Peucker on a line of points, loosened until at most `max_points` remain.
pub fn simplify(line: &[Point], max_points: usize) -> Vec<Point> {
    if line.len() <= 2 {
        return line.to_vec();
    }
    let mut tolerance = 0.000_03; // degrees, about 3 m
    loop {
        let kept = douglas_peucker(line, tolerance);
        if kept.len() <= max_points.max(2) {
            return kept;
        }
        tolerance *= 2.0;
    }
}

fn douglas_peucker(line: &[Point], tolerance: f64) -> Vec<Point> {
    let scale = line[0].lat.to_radians().cos().max(0.01); // a degree of longitude is shorter away from the equator
    let xy = |p: Point| (p.lon * scale, p.lat);
    let mut keep = vec![false; line.len()];
    keep[0] = true;
    keep[line.len() - 1] = true;
    let mut stack = vec![(0, line.len() - 1)];
    while let Some((first, last)) = stack.pop() {
        let (ax, ay) = xy(line[first]);
        let (bx, by) = xy(line[last]);
        let (dx, dy) = (bx - ax, by - ay);
        let length = (dx * dx + dy * dy).sqrt();
        let mut far = (0.0, first);
        for (i, p) in line.iter().enumerate().take(last).skip(first + 1) {
            let (px, py) = xy(*p);
            let d = if length == 0.0 {
                ((px - ax).powi(2) + (py - ay).powi(2)).sqrt()
            } else {
                ((px - ax) * dy - (py - ay) * dx).abs() / length
            };
            if d > far.0 {
                far = (d, i);
            }
        }
        if far.0 > tolerance {
            keep[far.1] = true;
            stack.push((first, far.1));
            stack.push((far.1, last));
        }
    }
    line.iter().zip(keep).filter(|(_, k)| *k).map(|(p, _)| *p).collect()
}

// ── Words and links ───────────────────────────────────────────────────────────

/// "350 m", "1,2 km", "128 km".
pub fn distance_text(metres: f64) -> String {
    if metres < 1000.0 {
        return format!("{} m", ((metres / 10.0).round() * 10.0).max(10.0) as i64);
    }
    let km = metres / 1000.0;
    if km >= 100.0 { format!("{} km", km.round() as i64) } else { format!("{km:.1} km").replace('.', ",") }
}

/// "4 mnt", "1 j 5 mnt".
pub fn duration_text(seconds: f64) -> String {
    let minutes = (seconds / 60.0).round().max(1.0) as i64;
    match (minutes / 60, minutes % 60) {
        (0, m) => format!("{m} mnt"),
        (h, 0) => format!("{h} j"),
        (h, m) => format!("{h} j {m} mnt"),
    }
}

/// Percent-encoding for a URL query value.
pub fn encode(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for byte in text.bytes() {
        match byte {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' | b',' => out.push(byte as char),
            _ => out.push_str(&format!("%{byte:02X}")),
        }
    }
    out
}

/// The same search in Google Maps, around a point when there is one.
pub fn search_url(text: &str, at: Option<Point>) -> String {
    match at {
        Some(p) => format!("https://www.google.com/maps/search/{}/@{:.6},{:.6},15z", encode(text), p.lat, p.lon),
        None => format!("https://www.google.com/maps/search/?api=1&query={}", encode(text)),
    }
}

/// A pin at a point in Google Maps.
pub fn place_url(at: Point) -> String {
    format!("https://www.google.com/maps/search/?api=1&query={}", at.text())
}

/// Directions in Google Maps (the app on a phone), from `from` to `to`.
pub fn directions_url(from: Point, to: Point, mode: Mode) -> String {
    format!(
        "https://www.google.com/maps/dir/?api=1&origin={}&destination={}&travelmode={}",
        from.text(),
        to.text(),
        mode.google()
    )
}

/// Google Maps' own embeddable directions page, the one its "share, embed a map" gives (no key).
pub fn embed_url(from: Point, to: Point, mode: Mode) -> String {
    format!(
        "https://www.google.com/maps/embed?origin=mfe&pb=!1m10!4m9!3e{}!4m3!3m2!1d{:.6}!2d{:.6}!4m3!3m2!1d{:.6}!2d{:.6}!3m1!1sid!5m1!1sid",
        mode.embed(),
        from.lat,
        from.lon,
        to.lat,
        to.lon
    )
}

impl Route {
    /// What the route card and the model get.
    pub fn to_value(&self, from: Point, to: Point, mode: Mode) -> Value {
        let (mut south, mut west, mut north, mut east) =
            (from.lat.min(to.lat), from.lon.min(to.lon), from.lat.max(to.lat), from.lon.max(to.lon));
        for p in &self.line {
            south = south.min(p.lat);
            north = north.max(p.lat);
            west = west.min(p.lon);
            east = east.max(p.lon);
        }
        let steps = self.steps.iter().map(|s| {
            Value::map(vec![
                ("text", Value::str(&s.text)),
                ("distance", Value::str(if s.distance_m > 0.0 { distance_text(s.distance_m) } else { String::new() })),
            ])
        });
        Value::map(vec![
            ("mode", Value::str(mode.key())),
            ("mode_label", Value::str(mode.label())),
            ("from", from.pair()),
            ("to", to.pair()),
            ("distance_m", Value::Float(self.distance_m.round())),
            ("duration_s", Value::Float(self.duration_s.round())),
            ("distance", Value::str(distance_text(self.distance_m))),
            ("duration", Value::str(duration_text(self.duration_s))),
            ("bbox", Value::List([south, west, north, east].iter().map(|v| Value::Float(round6(*v))).collect())),
            ("line", Value::List(self.line.iter().map(|p| p.pair()).collect())),
            ("steps", Value::List(steps.collect())),
            ("google_maps", Value::str(directions_url(from, to, mode))),
            ("embed", Value::str(embed_url(from, to, mode))),
        ])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at() -> Point {
        Point::new(-8.6705, 115.2126).unwrap()
    }

    #[test]
    fn kinds_from_what_people_say() {
        assert_eq!(kind("Restoran terdekat").unwrap().key, "restaurant");
        assert_eq!(kind("apotek").unwrap().key, "pharmacy");
        assert_eq!(kind("pom bensin dekat sini").unwrap().key, "fuel");
        assert_eq!(kind("restaurants").unwrap().key, "restaurant");
        assert_eq!(kind("fast_food").unwrap().key, "fast_food");
        assert_eq!(kind("tempat makan").unwrap().key, "food");
        assert!(kind("bakso").is_none());
        assert_eq!(photon_words(kind("restoran").unwrap(), "Restoran terdekat"), ["restoran", "restaurant", "resto"]);
        assert!(kind("   ").is_none());
        let q = overpass_query(kind("masjid").unwrap(), at(), 2000);
        assert_eq!(
            q,
            r#"[out:json][timeout:9];nwr["amenity"="place_of_worship"]["religion"="muslim"](around:2000,-8.6705,115.2126);out center 200;"#
        );
    }

    #[test]
    fn overpass_places_nearest_first() {
        let json = r#"{"elements":[
            {"type":"node","id":1,"lat":-8.68,"lon":115.2126,"tags":{"name":"Warung Jauh","amenity":"restaurant","cuisine":"indonesian;balinese"}},
            {"type":"way","id":2,"center":{"lat":-8.671,"lon":115.2126},"tags":{"amenity":"fast_food","addr:street":"Jalan Teuku Umar","addr:housenumber":"5","addr:city":"Denpasar"}},
            {"type":"node","id":3,"lat":-8.6715,"lon":115.2126,"tags":{"name":"Kopi Dekat","amenity":"cafe","website":"https://kopi.example","opening_hours":"Mo-Su 08:00-22:00"}},
            {"type":"node","id":4,"lat":-8.67151,"lon":115.21261,"tags":{"name":"kopi dekat","amenity":"cafe"}},
            {"type":"node","id":5,"tags":{"name":"Tanpa titik"}}
        ]}"#;
        let food = kind("food").unwrap();
        let places = from_overpass(json, at(), food).unwrap();
        assert_eq!(places.len(), 4);
        let (shown, inside) = nearest(places, Some(1.0), 10);
        assert_eq!(inside, 2); // Warung Jauh is 1.06 km away; the twin of Kopi Dekat is one place
        let names: Vec<&str> = shown.iter().map(|p| p.name.as_str()).collect();
        assert_eq!(names, ["Kopi Dekat", "Makanan cepat saji tanpa nama"]);
        assert_eq!(shown[0].category, "Kafe");
        assert_eq!(shown[0].website.as_deref(), Some("https://kopi.example"));
        assert_eq!(shown[1].address.as_deref(), Some("Jalan Teuku Umar 5, Denpasar"));
        assert_eq!(shown[1].osm.as_deref(), Some("way/2"));
        let (far, inside) = nearest(from_overpass(json, at(), food).unwrap(), Some(0.01), 10);
        assert_eq!((far.len(), inside), (3, 0)); // nothing inside: the nearest found instead
        assert!(from_overpass("<html>", at(), food).is_err());
    }

    #[test]
    fn photon_places() {
        let json = r#"{"features":[
            {"geometry":{"coordinates":[115.2126,-8.672]},"properties":{"name":"Apotek Kimia","osm_key":"amenity","osm_value":"pharmacy","street":"Jalan Gatot Subroto","city":"Denpasar","state":"Bali","osm_type":"N","osm_id":9}},
            {"geometry":{"coordinates":[115.2,-8.6]},"properties":{"osm_key":"amenity","osm_value":"pharmacy"}},
            {"geometry":{"coordinates":[115.21,-8.67]},"properties":{"name":"Toko Sesuatu","osm_key":"shop","osm_value":"second_hand"}}
        ]}"#;
        let places = from_photon(json, Some(at())).unwrap();
        assert_eq!(places.len(), 2);
        assert_eq!(places[0].category, "Apotek");
        assert_eq!(places[0].address.as_deref(), Some("Jalan Gatot Subroto, Denpasar, Bali"));
        assert_eq!(places[0].osm.as_deref(), Some("node/9"));
        assert_eq!(places[1].category, "Second hand");
        assert!(from_photon(json, None).unwrap()[0].distance_km.is_none());
    }

    #[test]
    fn routes_in_indonesian() {
        let json = r#"{"code":"Ok","routes":[{"distance":3580.4,"duration":282.2,
            "geometry":{"coordinates":[[115.2126,-8.6705],[115.2127,-8.6704],[115.2128,-8.6703],[115.22,-8.65]]},
            "legs":[{"steps":[
              {"distance":120,"name":"Gang Cendrawasih","maneuver":{"type":"depart","modifier":"straight"}},
              {"distance":900,"name":"Jalan Teuku Umar","maneuver":{"type":"turn","modifier":"right"}},
              {"distance":0.4,"name":"","maneuver":{"type":"new name","modifier":"straight"}},
              {"distance":400,"name":"Jalan Diponegoro","maneuver":{"type":"roundabout","exit":2}},
              {"distance":0,"name":"","maneuver":{"type":"arrive"}}]}]}]}"#;
        let route = from_osrm(json).unwrap();
        let texts: Vec<&str> = route.steps.iter().map(|s| s.text.as_str()).collect();
        assert_eq!(
            texts,
            [
                "Mulai dari Gang Cendrawasih",
                "Belok kanan ke Jalan Teuku Umar",
                "Di bundaran, ambil jalan keluar ke-2 ke Jalan Diponegoro",
                "Sampai di tujuan"
            ]
        );
        assert_eq!(route.line.len(), 3); // the middle point of a straight run goes
        assert!(
            from_osrm(r#"{"code":"NoRoute","message":"Impossible route"}"#).unwrap_err().contains("Impossible route")
        );
        let to = Point::new(-8.65, 115.22).unwrap();
        let Value::Map(card) = route.to_value(at(), to, Mode::parse("motor").unwrap()) else { panic!() };
        let get = |k: &str| card.iter().find(|(key, _)| key == k).map(|(_, v)| v.clone()).unwrap();
        assert_eq!(get("distance"), Value::str("3,6 km"));
        assert_eq!(get("duration"), Value::str("5 mnt"));
        assert_eq!(
            get("google_maps"),
            Value::str(
                "https://www.google.com/maps/dir/?api=1&origin=-8.670500,115.212600&destination=-8.650000,115.220000&travelmode=two-wheeler"
            )
        );
        assert!(matches!(get("embed"), Value::Str(s) if s.contains("!3e0!4m3!3m2!1d-8.670500!2d115.212600")));
    }

    #[test]
    fn words_and_links() {
        assert_eq!(distance_text(4.0), "10 m");
        assert_eq!(distance_text(347.0), "350 m");
        assert_eq!(distance_text(1234.0), "1,2 km");
        assert_eq!(distance_text(128_400.0), "128 km");
        assert_eq!(duration_text(20.0), "1 mnt");
        assert_eq!(duration_text(3900.0), "1 j 5 mnt");
        assert_eq!(duration_text(7200.0), "2 j");
        assert_eq!(encode("Nasi & Sate"), "Nasi%20%26%20Sate");
        assert_eq!(
            search_url("kopi susu", Some(at())),
            "https://www.google.com/maps/search/kopi%20susu/@-8.670500,115.212600,15z"
        );
        assert_eq!(Mode::parse("jalan kaki").unwrap(), Mode::Walk);
        assert!(Mode::parse("helikopter").is_err());
        assert_eq!(
            route_path(Mode::Walk, at(), at()),
            "/routed-foot/route/v1/driving/115.212600,-8.670500;115.212600,-8.670500"
        );
        assert!(Point::new(95.0, 0.0).is_err());
        let long: Vec<Point> =
            (0..5000).map(|i| Point::new(-8.0 + (i as f64) * 1e-4, 115.0 + ((i % 7) as f64) * 1e-3).unwrap()).collect();
        assert!(simplify(&long, 1500).len() <= 1500);
    }
}
