
import requests
import sys

def verify():
    url = "http://localhost:8000/report-gen"
    data = {"query": "Sichuan news"}
    try:
        print(f"Sending POST to {url}...")
        resp = requests.post(url, data=data, timeout=120)
        print(f"Status Code: {resp.status_code}")
        print(f"Content-Type: {resp.headers.get('Content-Type')}")
        
        if resp.status_code == 200 and "application/pdf" in resp.headers.get("Content-Type", ""):
            with open("test_report.pdf", "wb") as f:
                f.write(resp.content)
            print("SUCCESS: PDF downloaded to test_report.pdf")
        else:
            print(f"FAILED: Unexpected response. Body preview: {resp.text[:200]}")
    except Exception as e:
        print(f"ERROR: {e}")

if __name__ == "__main__":
    verify()
