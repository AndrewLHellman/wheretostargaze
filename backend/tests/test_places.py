import asyncio
import math
import time
import httpx
import pytest
from shapely.geometry import Point, Polygon
from unittest.mock import AsyncMock, MagicMock, patch
from services.places import (
    calculate_stargazing_score,
    search_nearby_places,
    find_best_stargazing_spots,
    get_places_http_client,
    close_places_http_client,
)

@pytest.mark.asyncio
async def test_search_nearby_places_no_api_key():
    """Test places search without API key"""
    with patch('services.places.settings.google_places_api_key', 'dummy_key_for_testing'):
        places = await search_nearby_places(38.9634, -92.3293)

        # Should return empty list when no API key
        assert isinstance(places, list)
        assert len(places) == 0

@pytest.mark.asyncio
async def test_search_nearby_places_with_mock():
    """Test places search with mocked API response"""
    mock_response = {
        'status': 'OK',
        'results': [
            {
                'name': 'Test Park',
                'geometry': {'location': {'lat': 38.97, 'lng': -92.33}},
                'rating': 4.5,
                'vicinity': '123 Test St',
                'place_id': 'test123',
                'types': ['park']
            }
        ]
    }

    with patch('services.places.settings.google_places_api_key', 'test_key'):
        with patch('httpx.AsyncClient.get') as mock_get:
            mock_get.return_value = AsyncMock(
                status_code=200,
                json=lambda: mock_response
            )
            mock_get.return_value.raise_for_status = lambda: None

            places = await search_nearby_places(38.9634, -92.3293)

            # Should return places from mock response
            assert isinstance(places, list)
            # Note: actual length depends on how many place_types are searched

@pytest.mark.asyncio
async def test_find_best_stargazing_spots():
    """Test finding best stargazing spots"""
    grid_points = [
        (38.9634, -92.3293),
        (38.9734, -92.3393),
        (38.9834, -92.3493)
    ]
    pollution_scores = [0.7, 0.5, 0.6]  # Middle one is darkest

    spots = await find_best_stargazing_spots(
        grid_points,
        pollution_scores,
        max_spots=3
    )

    # Should return spots
    assert isinstance(spots, list)
    assert len(spots) > 0
    assert len(spots) <= 3

    # First spot should have lowest pollution
    if len(spots) > 1:
        assert spots[0]['pollution_score'] <= spots[1]['pollution_score']

@pytest.mark.asyncio
async def test_find_best_stargazing_spots_structure():
    """Test that spots have correct structure"""
    grid_points = [(38.9634, -92.3293)]
    pollution_scores = [0.5]

    spots = await find_best_stargazing_spots(
        grid_points,
        pollution_scores,
        max_spots=1
    )

    assert len(spots) > 0
    spot = spots[0]

    # Check required fields
    assert 'name' in spot
    assert 'lat' in spot
    assert 'lon' in spot
    assert 'place_type' in spot
    assert 'pollution_score' in spot

    # Check types
    assert isinstance(spot['name'], str)
    assert isinstance(spot['lat'], float)
    assert isinstance(spot['lon'], float)
    assert isinstance(spot['place_type'], str)
    assert isinstance(spot['pollution_score'], float)


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_deduplicates_rounded_cells():
    """Clustered top-10 points snapping to the same 0.1-degree cell trigger one lookup per cell."""
    grid_points = [
        (38.96, -92.33),
        (38.97, -92.34),
        (38.98, -92.32),
        (38.99, -92.31),
        (39.01, -92.29),
        (38.81, -92.21),
        (38.82, -92.22),
        (38.83, -92.23),
        (38.84, -92.24),
        (38.79, -92.19),
    ]
    pollution_scores = [0.10 + i * 0.05 for i in range(10)]
    called_cells = []

    async def fake_search(lat, lon, radius_meters=5000):
        called_cells.append((lat, lon, radius_meters))
        return [
            {
                'name': f'Park {lat},{lon}',
                'lat': lat,
                'lon': lon,
                'place_type': 'park',
                'rating': None,
                'address': 'Test Address',
                'place_id': f'pid_{lat}_{lon}',
            }
        ]

    async def fake_pollution(lat, lon):
        return 0.1 if round(lat, 1) == 39.0 else 0.4

    async def fake_tree_batch(points):
        return [0.1 for _ in points]

    with patch('services.places.search_nearby_places', side_effect=fake_search), \
         patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
         patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            max_spots=10,
        )

    assert called_cells == [(39.0, -92.3, 8000), (38.8, -92.2, 8000)]
    assert [spot['place_id'] for spot in spots] == ['pid_39.0_-92.3', 'pid_38.8_-92.2']


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_bounded_concurrency():
    """Unique cell lookups execute concurrently but are bounded by Semaphore(5)."""
    grid_points = [(38.0 + i * 0.2, -92.0 - i * 0.2) for i in range(8)]
    pollution_scores = [0.1 + i * 0.05 for i in range(8)]

    in_flight = 0
    max_in_flight = 0

    async def fake_search(lat, lon, radius_meters=5000):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        return [
            {
                'name': f'Spot {lat},{lon}',
                'lat': lat,
                'lon': lon,
                'place_type': 'park',
                'rating': None,
                'address': None,
                'place_id': f'id_{lat}_{lon}',
            }
        ]

    with patch('services.places.search_nearby_places', side_effect=fake_search):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            max_spots=10,
        )

    assert len(spots) == 8
    assert max_in_flight > 1
    assert max_in_flight <= 5


@pytest.mark.asyncio
async def test_shared_http_client_reuse_and_lifecycle():
    """Shared AsyncClient is reused across lookups, configured with limits, and recreated after close."""
    await close_places_http_client()
    try:
        client1 = get_places_http_client()
        client2 = get_places_http_client()
        assert client1 is client2
        assert not client1.is_closed
        assert client1.timeout == httpx.Timeout(10.0)

        seen_clients = []

        async def fake_post(self, url, json=None, headers=None, timeout=None):
            seen_clients.append(self)
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            resp.json.return_value = {'places': []}
            return resp

        with patch('services.places.settings.google_places_api_key', 'test_key'), \
             patch.object(httpx.AsyncClient, 'post', new=fake_post):
            await search_nearby_places(38.96, -92.33, radius_meters=8000)
            await search_nearby_places(38.81, -92.21, radius_meters=8000)

        assert len(seen_clients) == 2
        assert seen_clients[0] is client1
        assert seen_clients[1] is client1

        await close_places_http_client()
        assert client1.is_closed

        client3 = get_places_http_client()
        assert client3 is not client1
        assert not client3.is_closed
    finally:
        await close_places_http_client()


@pytest.mark.asyncio
async def test_shutdown_event_closes_places_http_client():
    """FastAPI shutdown_event closes the shared Google Places AsyncClient."""
    from main import shutdown_event

    await close_places_http_client()
    client = get_places_http_client()
    assert not client.is_closed

    with patch('main.close_redis', new_callable=AsyncMock), \
         patch('main.close_light_pollution_data'), \
         patch('main.close_tree_density_data'), \
         patch('main.db.close'):
        await shutdown_event()

    assert client.is_closed


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_dict_copy_isolation():
    """Returned spot dicts are copied so cached place dicts are never mutated and null place_id is deduplicated."""
    # Both points snap to (39.0, -92.3)
    grid_points = [(38.96, -92.33), (38.99, -92.31)]
    pollution_scores = [0.2, 0.6]
    cloud_covers = [10.0, 40.0]
    tree_densities = [0.1, 0.5]

    shared_place = {
        'name': 'Unnamed ID Overlook',
        'lat': 38.97,
        'lon': -92.32,
        'place_type': 'park',
        'rating': None,
        'address': '123 Ridge Rd',
        'place_id': None,
    }
    original_snapshot = dict(shared_place)

    async def fake_search(lat, lon, radius_meters=5000):
        return [shared_place]

    async def fake_pollution(lat, lon):
        return 0.25

    async def fake_tree_batch(points):
        return [0.15 for _ in points]

    with patch('services.places.search_nearby_places', side_effect=fake_search), \
         patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
         patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            cloud_covers=cloud_covers,
            tree_density_scores=tree_densities,
            max_spots=5,
        )

    assert len(spots) == 1
    assert spots[0] is not shared_place
    assert spots[0]['pollution_score'] == 0.25
    assert spots[0]['cloud_cover'] == 10.0
    assert spots[0]['tree_density_score'] == 0.15
    # Original dict returned by search_nearby_places remains untouched
    assert shared_place == original_snapshot


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_order_parity_and_max_spots():
    """Preserves exact score ranking, priority_types tie-breaking, deduplication, and max_spots truncation."""
    grid_points = [
        (38.11, -92.11),  # Cell A: (38.1, -92.1), score rank #2
        (38.22, -92.22),  # Cell B: (38.2, -92.2), score rank #1
        (38.12, -92.12),  # Cell A again, score rank #3
        (38.33, -92.33),  # Cell C: (38.3, -92.3), score rank #4
    ]
    pollution_scores = [0.3, 0.1, 0.5, 0.7]

    cell_data = {
        (38.2, -92.2): [
            {'name': '', 'lat': 38.2, 'lon': -92.2, 'place_type': 'campground', 'rating': None, 'address': None, 'place_id': 'empty_name'},
            {'name': 'B POI', 'lat': 38.2, 'lon': -92.2, 'place_type': 'point_of_interest', 'rating': None, 'address': None, 'place_id': 'b_poi'},
            {'name': 'B Camp', 'lat': 38.2, 'lon': -92.2, 'place_type': 'campground', 'rating': None, 'address': None, 'place_id': 'b_camp'},
            {'name': 'B Park', 'lat': 38.2, 'lon': -92.2, 'place_type': 'park', 'rating': None, 'address': None, 'place_id': 'shared_id'},
        ],
        (38.1, -92.1): [
            {'name': 'A Dup Park', 'lat': 38.1, 'lon': -92.1, 'place_type': 'park', 'rating': None, 'address': None, 'place_id': 'shared_id'},
            {'name': 'A Camp', 'lat': 38.1, 'lon': -92.1, 'place_type': 'campground', 'rating': None, 'address': None, 'place_id': 'a_camp'},
            {'name': 'A Other', 'lat': 38.1, 'lon': -92.1, 'place_type': 'other', 'rating': None, 'address': None, 'place_id': 'a_other'},
        ],
        (38.3, -92.3): [
            {'name': 'C Camp', 'lat': 38.3, 'lon': -92.3, 'place_type': 'campground', 'rating': None, 'address': None, 'place_id': 'c_camp'},
        ],
    }

    async def fake_search(lat, lon, radius_meters=5000):
        return cell_data[(round(lat, 1), round(lon, 1))]

    pollution_by_coord = {
        (38.2, -92.2): 0.1,
        (38.1, -92.1): 0.3,
        (38.3, -92.3): 0.7,
    }

    async def fake_pollution(lat, lon):
        return pollution_by_coord[(lat, lon)]

    async def fake_tree_batch(points):
        return [0.0 for _ in points]

    with patch('services.places.search_nearby_places', side_effect=fake_search), \
         patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
         patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            max_spots=4,
        )

    assert [s['name'] for s in spots] == ['B Camp', 'B Park', 'B POI', 'A Camp']
    assert [s['pollution_score'] for s in spots] == [0.1, 0.1, 0.1, 0.3]


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_isolates_cell_errors():
    """A failing cell returns [] without aborting sibling cells in asyncio.gather."""
    await close_places_http_client()
    grid_points = [(38.11, -92.11), (38.22, -92.22)]
    pollution_scores = [0.1, 0.2]

    async def fake_post(self, url, json=None, headers=None, timeout=None):
        center = json['locationRestriction']['circle']['center']
        if center['latitude'] == 38.1:
            raise httpx.ConnectError("simulated upstream failure")
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {
            'places': [
                {
                    'id': 'healthy_park',
                    'displayName': {'text': 'Healthy Park'},
                    'location': {'latitude': 38.2, 'longitude': -92.2},
                    'types': ['park'],
                    'formattedAddress': '456 Clear Sky Ln',
                }
            ]
        }
        return resp

    async def fake_pollution(lat, lon):
        return 0.22

    async def fake_tree_batch(points):
        return [0.05 for _ in points]

    try:
        with patch('services.places.settings.google_places_api_key', 'test_key'), \
             patch.object(httpx.AsyncClient, 'post', new=fake_post), \
             patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
             patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch):
            spots = await find_best_stargazing_spots(
                grid_points,
                pollution_scores,
                max_spots=5,
            )

        assert len(spots) == 1
        assert spots[0]['name'] == 'Healthy Park'
        assert spots[0]['pollution_score'] == 0.22
        assert spots[0]['tree_density_score'] == 0.05
    finally:
        await close_places_http_client()


@pytest.mark.asyncio
async def test_regression_duplicate_cells_single_post_and_parallel_execution():
    """Regression: duplicate 0.1-degree cells must issue 1 POST per unique cell and run concurrently."""
    await close_places_http_client()
    # Pre-warm the shared client so elapsed time measures request concurrency rather than SSL init
    get_places_http_client()

    grid_points = [
        (38.96, -92.33), (38.97, -92.34), (38.98, -92.32), (38.99, -92.31), (39.01, -92.29),
        (38.81, -92.21), (38.82, -92.22), (38.83, -92.23), (38.84, -92.24), (38.79, -92.19),
    ]
    pollution_scores = [0.1 + i * 0.05 for i in range(10)]

    post_calls = 0
    in_flight = 0
    max_in_flight = 0
    simulated_latency_s = 0.15

    async def fake_post(self, url, json=None, headers=None, timeout=None):
        nonlocal post_calls, in_flight, max_in_flight
        post_calls += 1
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(simulated_latency_s)
        in_flight -= 1

        center = json['locationRestriction']['circle']['center']
        lat, lon = center['latitude'], center['longitude']
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {
            'places': [
                {
                    'id': f'place_{lat}_{lon}',
                    'displayName': {'text': f'Park {lat},{lon}'},
                    'location': {'latitude': lat, 'longitude': lon},
                    'types': ['park'],
                    'formattedAddress': '123 Dark Sky Rd',
                }
            ]
        }
        return resp

    try:
        with patch('services.places.settings.google_places_api_key', 'test_key'), \
             patch.object(httpx.AsyncClient, 'post', new=fake_post):
            t0 = time.perf_counter()
            spots = await find_best_stargazing_spots(
                grid_points,
                pollution_scores,
                max_spots=10,
            )
            elapsed = time.perf_counter() - t0

        # Must deduplicate 10 points -> 2 unique 0.1-degree cells
        assert post_calls == 2
        # Must execute the 2 unique cells concurrently (serial 2x150ms would be >= 300ms)
        assert max_in_flight == 2
        assert elapsed < 0.28
        assert len(spots) == 2
    finally:
        await close_places_http_client()


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_filters_out_of_bounds_and_invalid_coords():
    """Spots outside the search polygon or with invalid/missing coordinates are rejected."""
    polygon = Polygon([
        (-92.40, 38.90),
        (-92.20, 38.90),
        (-92.20, 39.10),
        (-92.40, 39.10),
    ])
    grid_points = [(39.00, -92.30)]
    pollution_scores = [0.2]

    places = [
        {
            'name': 'Inside Dark Park',
            'lat': 39.02,
            'lon': -92.31,
            'place_type': 'park',
            'rating': None,
            'address': 'Inside Rd',
            'place_id': 'inside_1',
        },
        {
            'name': 'Outside Far Park',
            'lat': 39.15,
            'lon': -92.30,
            'place_type': 'campground',
            'rating': None,
            'address': 'Outside Rd',
            'place_id': 'outside_1',
        },
        {
            'name': 'On Boundary Park',
            'lat': 38.90,
            'lon': -92.30,
            'place_type': 'park',
            'rating': None,
            'address': 'Boundary Rd',
            'place_id': 'boundary_1',
        },
        {
            'name': 'Missing Lat Park',
            'lat': None,
            'lon': -92.30,
            'place_type': 'park',
            'rating': None,
            'address': None,
            'place_id': 'no_lat',
        },
        {
            'name': 'NaN Lon Park',
            'lat': 39.01,
            'lon': math.nan,
            'place_type': 'park',
            'rating': None,
            'address': None,
            'place_id': 'nan_lon',
        },
        {
            'name': 'Bool Coord Park',
            'lat': True,
            'lon': -92.30,
            'place_type': 'park',
            'rating': None,
            'address': None,
            'place_id': 'bool_lat',
        },
    ]

    async def fake_search(lat, lon, radius_meters=5000):
        return places

    scored_coords = []

    async def fake_pollution(lat, lon):
        scored_coords.append((lat, lon))
        return 0.15

    async def fake_tree_batch(points):
        return [0.1 for _ in points]

    with patch('services.places.search_nearby_places', side_effect=fake_search), \
         patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
         patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            cloud_covers=[10.0],
            tree_density_scores=[0.2],
            max_spots=10,
            polygon=polygon,
        )

    assert [s['place_id'] for s in spots] == ['inside_1']
    assert scored_coords == [(39.02, -92.31)]
    assert all(polygon.contains(Point(s['lon'], s['lat'])) for s in spots)


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_rescores_exact_coordinates_and_reranks():
    """Nearby urban park in a dark grid cell is re-scored at its own coordinates and ranked below a darker park."""
    polygon = Polygon([
        (-92.50, 38.70),
        (-92.00, 38.70),
        (-92.00, 39.20),
        (-92.50, 39.20),
    ])
    # Grid point 0 has the best grid score, grid point 1 has a worse grid score
    grid_points = [
        (39.00, -92.30),  # Parent cell 1 (dark grid point, 5% cloud)
        (38.80, -92.20),  # Parent cell 2 (moderately dark grid point, 20% cloud)
        (39.04, -92.34),  # Bright urban grid point with 80% cloud
    ]
    pollution_scores = [0.10, 0.35, 0.90]
    cloud_covers = [5.0, 20.0, 80.0]
    tree_densities = [0.10, 0.30, 0.50]

    # Cell (39.0, -92.3) returns an urban edge park closer to (39.04, -92.34)
    # Cell (38.8, -92.2) returns a genuinely dark rural park
    cell_data = {
        (39.0, -92.3): [
            {
                'name': 'Urban Edge Park',
                'lat': 39.045,
                'lon': -92.345,
                'place_type': 'campground',
                'rating': None,
                'address': 'City Edge',
                'place_id': 'urban_park',
            },
        ],
        (38.8, -92.2): [
            {
                'name': 'True Dark Hollow',
                'lat': 38.805,
                'lon': -92.205,
                'place_type': 'park',
                'rating': None,
                'address': 'Rural Route',
                'place_id': 'dark_park',
            },
        ],
    }

    async def fake_search(lat, lon, radius_meters=5000):
        return cell_data.get((round(lat, 1), round(lon, 1)), [])

    pollution_calls = []

    async def fake_pollution(lat, lon):
        pollution_calls.append((lat, lon))
        if (lat, lon) == (39.045, -92.345):
            return 0.85  # Bright urban park despite dark parent grid point
        return 0.12  # Truly dark rural park

    tree_batch_calls = []

    async def fake_tree_batch(points):
        tree_batch_calls.append(list(points))
        return [0.60 if pt == (39.045, -92.345) else 0.15 for pt in points]

    weights = dict(pollution_weight=0.6, cloud_weight=0.25, tree_weight=0.15)

    with patch('services.places.search_nearby_places', side_effect=fake_search), \
         patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
         patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch), \
         patch('services.cloud_cover.get_cloud_cover', new=AsyncMock(side_effect=AssertionError("Should not call weather API"))):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            cloud_covers=cloud_covers,
            tree_density_scores=tree_densities,
            max_spots=10,
            polygon=polygon,
            **weights,
        )

    assert [s['place_id'] for s in spots] == ['dark_park', 'urban_park']

    # Verify exact-coordinate evaluation occurred for each spot's own coords
    assert set(pollution_calls) == {(39.045, -92.345), (38.805, -92.205)}
    assert len(tree_batch_calls) == 1
    assert set(tree_batch_calls[0]) == {(39.045, -92.345), (38.805, -92.205)}

    dark_spot, urban_spot = spots[0], spots[1]
    assert dark_spot['pollution_score'] == 0.12
    assert dark_spot['tree_density_score'] == 0.15
    assert dark_spot['cloud_cover'] == 20.0  # Nearest grid sample is (38.80, -92.20)
    assert dark_spot['stargazing_score'] == pytest.approx(
        calculate_stargazing_score(0.12, 20.0, 0.15, **weights)
    )

    assert urban_spot['pollution_score'] == 0.85
    assert urban_spot['tree_density_score'] == 0.60
    assert urban_spot['cloud_cover'] == 80.0  # Nearest grid sample is (39.04, -92.34)
    assert urban_spot['stargazing_score'] == pytest.approx(
        calculate_stargazing_score(0.85, 80.0, 0.60, **weights)
    )
    assert dark_spot['stargazing_score'] > urban_spot['stargazing_score']


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_deduplicates_null_and_empty_place_ids():
    """Places lacking place_id are deduplicated by normalized name and 4-decimal coordinates across cells."""
    grid_points = [(39.00, -92.30), (38.80, -92.20)]
    pollution_scores = [0.2, 0.3]

    cell_data = {
        (39.0, -92.3): [
            {
                'name': '  Starry   Ridge Park ',
                'lat': 38.91234,
                'lon': -92.25674,
                'place_type': 'park',
                'rating': None,
                'address': 'Ridge Rd',
                'place_id': None,
            },
            {
                'name': 'starry ridge park',
                'lat': 38.91231,  # Rounds to 38.9123
                'lon': -92.25671,  # Rounds to -92.2567
                'place_type': 'park',
                'rating': None,
                'address': 'Ridge Rd',
                'place_id': '',
            },
        ],
        (38.8, -92.2): [
            {
                'name': 'STARRY RIDGE PARK',
                'lat': 38.91233,
                'lon': -92.25672,
                'place_type': 'park',
                'rating': None,
                'address': 'Ridge Rd',
                'place_id': '   ',
            },
            {
                'name': 'Starry Ridge Park',
                'lat': 38.9200,  # Different coordinates -> distinct spot
                'lon': -92.2500,
                'place_type': 'park',
                'rating': None,
                'address': 'North Ridge Rd',
                'place_id': None,
            },
        ],
    }

    async def fake_search(lat, lon, radius_meters=5000):
        return cell_data[(round(lat, 1), round(lon, 1))]

    async def fake_pollution(lat, lon):
        return 0.2

    async def fake_tree_batch(points):
        return [0.1 for _ in points]

    with patch('services.places.search_nearby_places', side_effect=fake_search), \
         patch('services.places.get_light_pollution_score', side_effect=fake_pollution), \
         patch('services.places.get_tree_density_scores_batch', side_effect=fake_tree_batch):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            max_spots=10,
        )

    assert len(spots) == 2
    assert {(round(s['lat'], 4), round(s['lon'], 4)) for s in spots} == {
        (38.9123, -92.2567),
        (38.9200, -92.2500),
    }


def test_api_spots_passes_polygon_and_returns_in_bounds_rescored_spots():
    """POST /api/spots passes the search polygon into find_best_stargazing_spots and returns only in-bounds rescored spots."""
    from fastapi.testclient import TestClient
    import main

    polygon = Polygon([
        (-92.40, 38.90),
        (-92.20, 38.90),
        (-92.20, 39.10),
        (-92.40, 39.10),
    ])
    grid_points = [(39.00, -92.30), (38.95, -92.25)]

    mock_locations = MagicMock()
    mock_locations.all.return_value = []

    async def fake_search(lat, lon, radius_meters=5000):
        return [
            {
                'name': 'Outside Park',
                'lat': 39.25,
                'lon': -92.30,
                'place_type': 'campground',
                'rating': None,
                'address': 'Far Away',
                'place_id': 'out_1',
            },
            {
                'name': 'Inside Bright Park',
                'lat': 39.01,
                'lon': -92.31,
                'place_type': 'campground',
                'rating': None,
                'address': 'Near City',
                'place_id': 'in_bright',
            },
            {
                'name': 'Inside Dark Park',
                'lat': 38.96,
                'lon': -92.26,
                'place_type': 'park',
                'rating': None,
                'address': 'Dark Valley',
                'place_id': 'in_dark',
            },
        ]

    async def fake_pollution(lat, lon):
        if (lat, lon) == (39.01, -92.31):
            return 0.80
        if (lat, lon) == (38.96, -92.26):
            return 0.10
        return 0.20

    async def fake_tree_batch(points):
        return [0.50 if pt == (39.01, -92.31) else 0.10 for pt in points]

    async def fake_cloud_area(points, sample_strategy="sparse"):
        return [15.0 for _ in points]

    with (
        patch.object(main, "locations", mock_locations),
        patch.object(main, "get_search_area", new=AsyncMock(return_value=polygon)),
        patch.object(main, "generate_grid_points", return_value=grid_points),
        patch.object(main, "get_light_pollution_score", side_effect=fake_pollution),
        patch.object(main, "get_tree_density_scores_batch", side_effect=fake_tree_batch),
        patch.object(main, "get_cloud_cover_for_area", side_effect=fake_cloud_area),
        patch("services.places.search_nearby_places", side_effect=fake_search),
        patch("services.places.get_light_pollution_score", side_effect=fake_pollution),
        patch("services.places.get_tree_density_scores_batch", side_effect=fake_tree_batch),
    ):
        client = TestClient(main.app)
        response = client.post(
            "/api/spots",
            json={
                "latitude": 39.0,
                "longitude": -92.3,
                "drive_time_minutes": 45,
                "pollution_weight": 60,
                "cloud_weight": 20,
                "tree_weight": 20,
            },
        )

    assert response.status_code == 200
    body = response.json()
    spots = body["recommended_spots"]
    assert [s["google_place_id"] for s in spots] == ["in_dark", "in_bright"]
    assert all(polygon.contains(Point(s["lon"], s["lat"])) for s in spots)
    assert spots[0]["pollution_score"] == 0.10
    assert spots[0]["tree_density_score"] == 0.10
    assert spots[1]["pollution_score"] == 0.80
    assert spots[1]["tree_density_score"] == 0.50
    assert spots[0]["stargazing_score"] > spots[1]["stargazing_score"]

