import httpx

BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


def main():
    with httpx.Client(base_url=BASE_URL, timeout=15.0) as client:
        
        res = client.post("/v1/sandbox/tenants", json={"name": "doorstep-ai-dev"})
        print("Tenant Status:", res.status_code)
        tenant_data = res.json()
        print("Tenant Response:", tenant_data)

        api_key = tenant_data.get("api_key") or tenant_data.get("token")
        if not api_key:
            print("Check the response keys above and copy your API key manually.")
            return

        # 2. Fetch first page of open NDRs using that key
        headers = {"Authorization": f"Bearer {api_key}"}
        ndr_res = client.get("/v1/ndr", params={"status": "open", "page": 1, "per_page": 3}, headers=headers)
        print("\nNDR Status:", ndr_res.status_code)
        print("Sample NDR Payload:", ndr_res.json())


if __name__ == "__main__":
    main()