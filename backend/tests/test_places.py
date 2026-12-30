import asyncio
import time
import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from services.places import (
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

    with patch('services.places.search_nearby_places', side_effect=fake_search):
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
    """Points sharing a cell copy place dicts so earlier entries and cached dicts are never mutated."""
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

    with patch('services.places.search_nearby_places', side_effect=fake_search):
        spots = await find_best_stargazing_spots(
            grid_points,
            pollution_scores,
            cloud_covers=cloud_covers,
            tree_density_scores=tree_densities,
            max_spots=5,
        )

    assert len(spots) == 2
    assert spots[0] is not spots[1]
    assert spots[0]['pollution_score'] == 0.2
    assert spots[0]['cloud_cover'] == 10.0
    assert spots[0]['tree_density_score'] == 0.1
    assert spots[1]['pollution_score'] == 0.6
    assert spots[1]['cloud_cover'] == 40.0
    assert spots[1]['tree_density_score'] == 0.5
    assert spots[0]['stargazing_score'] > spots[1]['stargazing_score']
    # Original dict returned by search_nearby_places remains untouched
    assert shared_place == original_snapshot


@pytest.mark.asyncio
async def test_find_best_stargazing_spots_order_parity_and_max_spots():
    """Preserves exact score ranking, priority_types order, deduplication, and max_spots truncation."""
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

    with patch('services.places.search_nearby_places', side_effect=fake_search):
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

    try:
        with patch('services.places.settings.google_places_api_key', 'test_key'), \
             patch.object(httpx.AsyncClient, 'post', new=fake_post):
            spots = await find_best_stargazing_spots(
                grid_points,
                pollution_scores,
                max_spots=5,
            )

        assert len(spots) == 1
        assert spots[0]['name'] == 'Healthy Park'
        assert spots[0]['pollution_score'] == 0.2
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

