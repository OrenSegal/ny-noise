import h3
import numpy as np
import pandas as pd
import pytest
import shapely

pytest.importorskip("geopandas")
from sklearn.model_selection import GroupKFold  # noqa: E402

from nynoise import export, factors, spatial  # noqa: E402


def test_complaints_aggregate_to_the_right_hex_and_month():
    a, b = (40.7580, -73.9855), (40.6782, -73.9442)
    raw = pd.DataFrame({
        "zip": ["10036", "10036", "11216"], "lat": [a[0], a[0] + 1e-5, b[0]], "lon": [a[1], a[1], b[1]],
        "type": ["Noise - Residential", "Noise - Street/Sidewalk", "Noise - Residential"],
        "created": pd.to_datetime(["2025-01-03 23:00", "2025-02-10 12:00", "2025-02-11 01:00"])})
    cells, months, heat = factors.complaint_cells(raw, pd.Timestamp("2025-01-01"), pd.Timestamp("2025-03-01"))
    ca = h3.latlng_to_cell(*a, factors.RES)
    row = cells.set_index("h3").loc[ca]
    assert row["complaints"] == 2 and row["residential"] == 1 and row["street"] == 1
    assert months == ["2025-01", "2025-02"] and row["monthly"] == [1, 1]
    assert row["night_share"] == 0.5 and row["night"] == 1
    assert heat["all"].sum() == 3 and heat["night"].sum() == 2  # the fine layer keeps every complaint-day


def test_repeat_caller_counts_once_per_day():
    raw = pd.DataFrame({"zip": ["10025"] * 4, "lat": [40.79] * 4, "lon": [-73.97] * 4,
                        "type": ["Noise - Helicopter"] * 3 + ["Noise - Residential"],
                        "created": pd.to_datetime(["2025-01-03 09:00", "2025-01-03 10:00", "2025-01-04 09:00", "2025-01-03 11:00"])})
    cells, _, _ = factors.complaint_cells(raw, pd.Timestamp("2025-01-01"), pd.Timestamp("2025-02-01"))
    row = cells.iloc[0]
    assert row["reports"] == 4 and row["complaints"] == 3 and row["helicopter"] == 2


def test_one_address_is_capped_but_neighbours_are_not():
    days = pd.date_range("2025-01-01", periods=100, freq="D")
    loud = pd.DataFrame({"lat": 40.79, "lon": -73.97, "created": days})  # one caller, 100 days
    quiet = pd.DataFrame({"lat": 40.79 + np.arange(10) * 1e-5, "lon": -73.9701, "created": days[:10]})  # 10 households once
    raw = pd.concat([loud, quiet]).assign(zip="10025", type="Noise - Residential")
    cells, _, _ = factors.complaint_cells(raw, pd.Timestamp("2025-01-01"), pd.Timestamp("2025-06-01"))
    row = cells.iloc[0]
    assert row["complaint_days"] == 110 and row["complaints"] == factors.REPEAT_CAP + 10
    assert row["top_address_share"] == round(100 / 110, 3)


def test_distance_and_length_on_known_geometry():
    line = np.array([shapely.LineString([(10, -50), (10, 50)])], dtype=object)
    pts = np.array([[0.0, 0.0], [30.0, 0.0]])
    assert np.allclose(factors.nearest_distance(pts, line), [10, 20])
    # a vertical line through a circle of radius 20 centred 10 ft away: chord = 2*sqrt(20^2-10^2)
    got = factors.length_within(np.array([[0.0, 0.0]]), line, r=20)[0]
    assert got == pytest.approx(2 * np.sqrt(300), rel=0.01)
    assert factors.count_within(pts, np.array([[1.0, 1.0], [100.0, 100.0]]), r=5).tolist() == [1, 0]


def test_exposure_is_inverse_square_with_30m_reference():
    home = np.array([[0.0, 0.0]])
    one_at = lambda d: factors.exposure(home, np.array([[d, 0.0]]))[0]
    assert one_at(factors.D0_FT) == pytest.approx(1, rel=0.02)          # 30 m away counts one
    assert one_at(2 * factors.D0_FT) == pytest.approx(0.25, rel=0.02)   # twice as far, a quarter
    assert one_at(0.0) == pytest.approx((factors.D0_FT / factors.DMIN_FT) ** 2)  # same lot: floored, not infinite
    assert one_at(factors.DMAX_FT + 10) == 0                            # beyond 150 m ignored


def synthetic_cells(n_side=22, seed=0):
    rng = np.random.default_rng(seed)
    center = h3.latlng_to_cell(40.73, -73.95, factors.RES)
    hexes = list(h3.grid_disk(center, n_side))[:3000]
    df = pd.DataFrame({"h3": hexes})
    df["units"] = rng.integers(0, 400, len(df))
    df["retail_area"] = rng.integers(0, 20000, len(df))
    df["commercial_area"] = df["retail_area"] * 2
    df["floors"] = rng.uniform(1, 20, len(df))
    for f in spatial.FEATURES:
        if f not in ("log_units", "log_retail", "log_commercial", "floors"):
            df[f] = rng.uniform(0, 5000, len(df)) if f.startswith(("d_", "len_")) else rng.poisson(5, len(df))
    rate = np.exp(0.6 * np.log1p(df["units"]) + 0.25 * df["bar_exposure"] - 2)
    df["complaints"] = rng.poisson(rate)
    df["night"] = rng.binomial(df["complaints"], 0.3)
    df["complaint_days"] = df["reports"] = df["complaints"]
    df["top_address_share"] = 0.2
    for t in ("residential", "street", "commercial", "vehicle", "helicopter"):
        df[t] = rng.poisson(rate / 5)
    return df


def test_spatial_folds_never_share_a_block():
    cells = synthetic_cells()
    groups = spatial.spatial_groups(cells)
    for tr, va in GroupKFold(5).split(cells, groups=groups):
        assert not set(groups[tr]) & set(groups[va])


def test_model_finds_signal_beyond_exposure_and_exports_consistent_json(monkeypatch):
    monkeypatch.setitem(spatial.PARAMS, "max_iter", 80)  # keep CI fast; the real fit uses 400
    cells = synthetic_cells()
    res = spatial.fit(cells)
    m = res["metrics"]
    assert m["skill_d2_over_units_only"] > 0  # bars carry real signal in the synthetic world
    assert "bar_exposure" in list(m["importance"])[:3]
    assert set(m["by_time"]) == {"day", "night"}
    cells["monthly"] = [[0, 1]] * len(cells)
    cells["night_share"] = 0.1
    out = export.cells_json(cells, res["scored"], {"months": ["2025-01", "2025-02"], "window_start": "a", "window_end": "b", "weeks": 104})
    n = len(out["h3"])
    assert n == len(cells) and all(len(col) == n for col in out["x"])
    assert len(out["drivers"]) == n and all(0 <= k < len(out["features"]) for d in out["drivers"] for k, _ in d)


def test_arenas_and_stadiums_are_split_and_small_fields_dropped():
    def el(name, size_deg, **tags):
        return {"type": "way", "tags": {"leisure": "stadium", "name": name, **tags},
                "bounds": {"minlat": 40.7, "maxlat": 40.7 + size_deg, "minlon": -73.9, "maxlon": -73.9 + size_deg}}
    els = [el("Madison Square Garden", 0.002, building="yes"), el("Barclays Center", 0.002, building="civic"),
           el("Yankee Stadium", 0.003), el("Forest Hills Stadium", 0.0015, building="yes"), el("PS 12 field", 0.0003)]
    assert len(factors.major_venues(els, indoor=True)) == 2
    assert len(factors.major_venues(els, indoor=False)) == 2  # Yankee + Forest Hills; the school field is too small


@pytest.mark.parametrize("fetch", [lambda: factors._overpass('way["highway"="motorway"];'), lambda: factors._census_reporter("061")])
def test_source_fetches_retry_a_dropped_connection(monkeypatch, fetch):
    import requests

    calls = []

    class Ok:
        status_code = 200
        def json(self): return {"elements": [], "data": {}}

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise requests.ConnectionError("reset by peer")
        return Ok()

    monkeypatch.setattr(requests, "post", flaky)
    monkeypatch.setattr(requests, "get", flaky)
    monkeypatch.setattr(factors.time, "sleep", lambda s: None)
    assert fetch() == {"elements": [], "data": {}} and len(calls) == 2  # one blip must not fail the weekly refresh


def test_overpass_tries_the_next_host_after_an_outage_or_a_partial_answer(monkeypatch):
    import requests

    asked = []

    class Reply:
        def __init__(self, status, body): self.status_code, self.body = status, body
        def json(self): return self.body

    replies = [Reply(502, {}), Reply(200, {"elements": [], "remark": "runtime error: Query timed out"}), Reply(200, {"elements": [{"id": 1}]})]

    def post(url, **kw):
        asked.append(url.split("/")[2])
        return replies[len(asked) - 1]

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(factors.time, "sleep", lambda s: None)
    assert factors._overpass("way;") == {"elements": [{"id": 1}]}
    assert asked == list(factors.OVERPASS_HOSTS)


@pytest.mark.parametrize("fetch, source", [
    (lambda: factors._overpass("way;"), "https://overpass-api.de/api/interpreter"),
    (lambda: factors._socrata("https://data.ny.gov/resource/x.json", {}), "https://data.ny.gov/resource/x.json"),
    (lambda: factors._census_reporter("061"), "Census Reporter, county 061"),
])
def test_an_answer_that_is_not_json_names_its_source_status_and_start(monkeypatch, capsys, fetch, source):
    import requests

    class Html:
        status_code = 200
        text = "<html>" + "x" * 300
        def raise_for_status(self): pass

        def json(self):
            raise requests.exceptions.JSONDecodeError("Expecting value", self.text, 0)

    for method in ("get", "post"):
        monkeypatch.setattr(requests, method, lambda *a, **kw: Html())
    with pytest.raises(requests.exceptions.JSONDecodeError):
        fetch()
    out = capsys.readouterr().out
    assert f"{source}: status 200, answer is not JSON: {Html.text[:200]!r}" in out
