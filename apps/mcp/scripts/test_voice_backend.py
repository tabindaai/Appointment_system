"""Verification script for testing integration with the Voice Agent Backend."""

import asyncio
import sys
from pathlib import Path

# Add src to sys.path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from dental_mcp.data.endpoints import BackendError
from dental_mcp.data.gateway import backend_client
from dental_mcp.core.config import settings


async def main():
    print("=" * 60)
    print("Dental MCP <-> Voice Agent Backend Connectivity Test")
    print("=" * 60)
    print(f"Target Voice Agent Base URL: {settings.voice_agent_base_url}")
    print(f"Supabase Project URL:       {settings.supabase_url}")
    print(f"LiveKit Cloud URL:          {settings.livekit_url}")
    print("-" * 60)

    # 1. Test public config
    print("\n1. Testing GET /api/v1/config ...")
    try:
        config = await backend_client.get_voice_agent_config()
        print(" SUCCESS! Backend returned public config:")
        for k, v in config.items():
            print(f"   - {k}: {v}")
    except BackendError as e:
        print(f" NOTE: Voice Backend unreachable at {settings.voice_agent_base_url}")
        print(f"   Reason: {e.message}")
        print("   If your colleague's ngrok tunnel is offline or changed, start it locally at http://localhost:8000 or update VOICE_AGENT_BASE_URL in .env.")

    # 2. Check clinical domain store fallback
    print("\n2. Checking Local Clinical Store (Dental Domain Entities)...")
    from dental_mcp.data.mock_store import clinical_store
    catalog = clinical_store.get_treatment_catalog("clinic_dev_001")
    print(f" SUCCESS! Local Clinical Store active with {len(catalog)} treatment types.")
    print("   Dental patients, appointments, dentists, and chairs will be safely managed here!")

    print("\n" + "=" * 60)
    print("All checks completed.")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
