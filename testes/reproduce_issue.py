import requests
import json
import sys

BASE_URL = "http://localhost:5001/api/reports-abandoned-day"

def test_route(date_start=None, date_end=None, description=""):
    params = {}
    if date_start:
        params['data_inicio'] = date_start
    if date_end:
        params['data_fim'] = date_end
    
    with open("reproduce_output.txt", "a", encoding="utf-8") as f:
        f.write(f"--- {description} ---\n")
        f.write(f"URL: {BASE_URL}\n")
        f.write(f"Params: {params}\n")
        
        try:
            response = requests.get(BASE_URL, params=params)
            f.write(f"Status Code: {response.status_code}\n")
            
            if response.status_code == 200:
                data = response.json()
                f.write(f"Response Data Type: {type(data)}\n")
                if isinstance(data, list):
                    f.write(f"Count: {len(data)}\n")
                    if len(data) > 0:
                        f.write(f"First item: {data[0]}\n")
                elif isinstance(data, dict):
                     f.write(f"Keys: {list(data.keys())}\n")
                     if 'rows' in data:
                         f.write(f"Rows count: {len(data['rows'])}\n")
                         # f.write(f"Sample row: {data['rows'][0] if data['rows'] else 'None'}\n")
                     else:
                        f.write(f"Data content keys: {list(data.keys())}\n")
            else:
                f.write(f"Error: {response.text}\n")
                
        except Exception as e:
            f.write(f"Exception: {e}\n")
        f.write("\n")

if __name__ == "__main__":
    # Clear file
    with open("reproduce_output.txt", "w", encoding="utf-8") as f:
        f.write("Starting Tests\n")

    # Test 1: No params (should return everything in the JSON)
    test_route(description="Test 1: No Params (Default)")

    # Test 2: Filter for Today (2026-02-13) - Should return records
    test_route(date_start="2026-02-13", date_end="2026-02-13", description="Test 2: Filter Today (2026-02-13)")

    # Test 3: Filter for Yesterday (2026-02-12) - Should return 0 records
    test_route(date_start="2026-02-12", date_end="2026-02-12", description="Test 3: Filter Yesterday (2026-02-12)")
