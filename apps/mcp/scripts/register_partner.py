"""Register Dental Clinic Operations MCP as a partner in the Voice Agent backend."""

import asyncio
import sys
from pathlib import Path

# Add src to sys.path
SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

from dental_mcp.data.endpoints import BackendError
from dental_mcp.data.gateway import backend_client


async def main():
    print("=" * 60)
    print("Registering Partner with Voice Agent Backend...")
    print("=" * 60)

    partner_name = "Dental Clinic Operations MCP"
    try:
        res = await backend_client.register_partner(
            name=partner_name,
            allowed_origins=["*"],
            max_total_sessions=5,
            max_sessions_per_partner=5,
            connects_per_minute=10,
        )
        print(" SUCCESS! Registered as partner:")
        print(f"   Name:        {res.get('name')}")
        print(f"   Partner ID:  {res.get('partner_id')}")
        api_key = res.get("api_key")
        print(f"   API Key:     {api_key}")
        print(f"   Warning:     {res.get('warning')}")

        if api_key:
            # Save into .env files
            root_env = Path(__file__).resolve().parent.parent.parent.parent / ".env"
            app_env = Path(__file__).resolve().parent.parent / ".env"
            for p in [root_env, app_env]:
                if p.exists():
                    content = p.read_text(encoding="utf-8")
                    if "PARTNER_API_KEY=" in content:
                        import re
                        new_content = re.sub(r"PARTNER_API_KEY=.*", f"PARTNER_API_KEY={api_key}", content)
                        p.write_text(new_content, encoding="utf-8")
                        print(f" Saved PARTNER_API_KEY into {p.name}")

    except BackendError as e:
        print(f" Result / Notice: {e.message}")
        if e.status_code == 409:
            print(" Note: Partner name already registered on the backend!")
            print(" If you already have your key, ensure it is set in .env.")


if __name__ == "__main__":
    asyncio.run(main())
