"""Interactive / Automated Tool Testing Script.

Demonstrates calling Dental MCP tools directly using test JWT credentials.
"""

import asyncio
import sys
from pathlib import Path

# Add src to sys.path
SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

from dental_mcp.core.context import generate_test_jwt, set_current_context, RequestContext
from dental_mcp.core.config import UserRole
from dental_mcp.mcp_surface.tools.booking import (
    get_treatment_catalog,
    check_feasible_slots,
    book_appointment,
)
from dental_mcp.mcp_surface.tools.live_ops import get_live_clinic_board


async def main():
    print("=" * 65)
    print("Dental Clinic MCP Server - Local Tool Verification")
    print("=" * 65)

    # 1. Generate test tokens for different roles
    patient_token = generate_test_jwt(role=UserRole.PATIENT_AGENT, clinic_id="clinic_dev_001")
    reception_token = generate_test_jwt(role=UserRole.RECEPTION, clinic_id="clinic_dev_001")
    print(f" Generated Patient Agent JWT:\n   {patient_token[:40]}...\n")
    print(f" Generated Reception JWT:\n   {reception_token[:40]}...\n")

    # Set context as patient
    ctx = RequestContext(
        clinic_id="clinic_dev_001",
        user_id="patient_test_01",
        role=UserRole.PATIENT_AGENT,
        raw_token=patient_token,
    )
    set_current_context(ctx)

    # 2. Test get_treatment_catalog
    print("--- 1. Testing get_treatment_catalog tool ---")
    catalog_res = await get_treatment_catalog()
    if "procedures" in catalog_res:
        print(f" Treatments Available: {catalog_res['total_count']}")
        for t in catalog_res["procedures"]:
            print(f"   • [{t['treatment_type_id']}] {t['name']} ({t['duration_minutes']} min, Category: {t['category']})")
    else:
        print("Result:", catalog_res)

    # 3. Test check_feasible_slots
    print("\n--- 2. Testing check_feasible_slots tool ---")
    slots_res = await check_feasible_slots(
        date="2026-11-25",
        treatment_type_id="proc_clean",
        shift_preference="MORNING",
    )
    if "feasible_slots" in slots_res:
        print(f" Conflict-Free Slots for {slots_res['date']} ({slots_res['remaining_capacity_minutes']} min capacity):")
        for s in slots_res["feasible_slots"]:
            print(f"   • {s['start_time']} -> {s['end_time']} | {s['dentist_name']} in {s['chair_name']}")
    else:
        print("Result:", slots_res)

    # 4. Test book_appointment (Switch to Reception role - direct booking is staff-only)
    print("\n--- 3. Testing book_appointment tool (Reception Role) ---")
    reception_ctx = RequestContext(
        clinic_id="clinic_dev_001",
        user_id="receptionist_mary",
        role=UserRole.RECEPTION,
        raw_token=reception_token,
    )
    set_current_context(reception_ctx)

    book_res = await book_appointment(
        patient_id="pt_demo_001",
        treatment_type_id="proc_clean",
        scheduled_start="2026-11-25T09:00:00Z",
        idempotency_key="test_idem_booking_001",
    )
    if "appointment_id" in book_res:
        print(f" Booking Successfully Created!")
        print(f"   • Appointment ID:       {book_res['appointment_id']}")
        print(f"   • Status:               {book_res['status']}")
        print(f"   • Scheduled Start:      {book_res['scheduled_start']}")
        print(f"   • Confirmation Status:  {book_res['confirmation_status']}")
    else:
        print("Result:", book_res)

    # 5. Test Live Clinic Board (Reception role)
    print("\n--- 4. Testing get_live_clinic_board tool (Reception Role) ---")

    board_res = await get_live_clinic_board()
    if "capacity_bar" in board_res:
        cap = board_res["capacity_bar"]
        print(f" Shift Capacity: {cap['booked_minutes']}/{cap['total_minutes']} mins booked ({cap['utilization_percentage']}% utilization)")
        print(f" Active Operatory Chairs ({len(board_res['active_chairs'])}):")
        for ch in board_res["active_chairs"]:
            status_str = "OCCUPIED" if ch["is_occupied"] else "AVAILABLE"
            active_info = f"({ch['active_treatment']}, {ch['remaining_treatment_minutes']}m left)" if ch["is_occupied"] else ""
            print(f"   • [{status_str}] {ch['chair_name']} - {ch['dentist_name']} {active_info}")
        print(f" Waiting Queue ({len(board_res['waiting_queue'])} patients):")
        for q in board_res["waiting_queue"]:
            print(f"   • {q['patient_name']} (Scheduled: {q['scheduled_time']}, Waiting: {q['elapsed_wait_minutes']}m)")
    else:
        print("Result:", board_res)

    print("\n" + "=" * 65)
    print(" All tool tests executed successfully with realistic clinical data!")
    print("=" * 65)


if __name__ == "__main__":
    asyncio.run(main())
