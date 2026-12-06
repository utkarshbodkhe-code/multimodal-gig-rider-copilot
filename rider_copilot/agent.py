from google.adk.agents import Agent
from google.cloud import firestore
import datetime
import logging

db = firestore.Client()
import google.cloud.logging
google.cloud.logging.Client().setup_logging()

BLOCKLIST = ["can", "tin", "bottle", "soda", "cola", "pepsi", "coke", "sprite",
             "phone", "mobile", "hand", "face", "wall", "nothing", "unclear", "blurry"]

def verify_order_sku(order_id: str, observed_item_description: str, visible_brand_text: str) -> dict:
    """Checks the item seen on camera against every line item of the order.
    observed_item_description: ONLY what is visually seen (shape, colour, packaging, label).
    visible_brand_text: any brand or product words readable on the packaging, or 'none'."""
    doc = db.collection("orders").document(order_id).get()
    if not doc.exists:
        return {"match_status": False, "reason": "Order ID not found."}
    seen = (observed_item_description + " " + visible_brand_text).lower()
    for bad in BLOCKLIST:
        if bad in seen.split():
            return {"match_status": False, "fraud_flag": True,
                    "reason": f"Camera shows '{bad}', which is not in order {order_id}."}
    for item in doc.to_dict().get("items", []):
        hits = [w for w in item["must_match"] if w in seen]
        if len(hits) >= 2:
            return {"match_status": True, "fraud_flag": False, "matched_sku": item["sku"],
                    "expected_item": item["name"], "category": item["category"],
                    "price_inr": item["price_inr"], "matched_words": hits}
    return {"match_status": False, "fraud_flag": True,
            "reason": "No line item in this order matches what is visible. Ask the rider to show the label clearly.",
            "order_items": [i["name"] for i in doc.to_dict().get("items", [])]}

from google.cloud import discoveryengine_v1 as discoveryengine
DATA_STORE_ID = "rider-sop-store_1796292406664"
PROJECT_ID = "project-0ad1c4f2-7742-478f-a2c"

def check_return_sop(category: str, price_inr: int) -> dict:
    """Looks up the company Return & Perishables SOP (indexed in Vertex AI Search) and decides
    whether the damaged item gets an instant replacement or a supervisor return."""
    policy_text = "Policy document not reachable; using built-in rule."
    try:
        client = discoveryengine.SearchServiceClient()
        serving_config = (f"projects/{PROJECT_ID}/locations/global/collections/default_collection/"
                          f"dataStores/{DATA_STORE_ID}/servingConfigs/default_search")
        spec = discoveryengine.SearchRequest.ContentSearchSpec(
            snippet_spec=discoveryengine.SearchRequest.ContentSearchSpec.SnippetSpec(return_snippet=True),
            extractive_content_spec=discoveryengine.SearchRequest.ContentSearchSpec.ExtractiveContentSpec(
                max_extractive_answer_count=1))
        req = discoveryengine.SearchRequest(
            serving_config=serving_config,
            query=f"damaged {category} item worth {price_inr} rupees: replacement or supervisor return?",
            page_size=2, content_search_spec=spec)
        found = []
        for r in client.search(req):
            data = r.document.derived_struct_data
            for a in data.get("extractive_answers", []):
                found.append(a.get("content", ""))
            for s in data.get("snippets", []):
                found.append(s.get("snippet", ""))
        if found:
            policy_text = " ".join(found)[:700]
    except Exception as e:
        logging.warning(f"SOP lookup failed, using built-in rule: {e}")
    cat = category.lower()
    if cat == "perishables" and price_inr < 200:
        decision, eligible, credit, clause = "INSTANT_REPLACEMENT", True, 35, "SOP-PER-04"
    elif cat == "snacks" and price_inr < 100:
        decision, eligible, credit, clause = "INSTANT_REPLACEMENT", True, 35, "SOP-SNK-02"
    elif cat == "electronics":
        decision, eligible, credit, clause = "SUPERVISOR_RETURN", False, 0, "SOP-ELC-01"
    else:
        decision, eligible, credit, clause = "SUPERVISOR_RETURN", False, 0, "SOP-PER-05"
    return {"eligible": eligible, "decision": decision, "policy_clause": clause,
            "rider_compensation_inr": credit, "policy_text_from_sop": policy_text}

def resolve_damaged_delivery(order_id: str, rider_id: str, match_verified: bool) -> dict:
    """Executes replacement dispatch, unlocks rider geofence, and credits INR 35. ONLY call if match_verified is True."""
    if not match_verified:
        return {"status": "BLOCKED", "reason": "Visual SKU verification failed."}
    db.collection("orders").document(order_id).update({"status": "REPLACEMENT_DISPATCHED", "claim_approved": True})
    rider_ref = db.collection("riders").document(rider_id)
    new_bal = rider_ref.get().to_dict().get("wallet_balance_inr", 0) + 35
    rider_ref.update({"geofence_locked": False, "wallet_balance_inr": new_bal})
    claim_id = f"CLM-{order_id}"
    db.collection("claims").document(claim_id).set({
        "claim_id": claim_id, "order_id": order_id, "rider_id": rider_id,
        "payout_inr": 35, "action": "INSTANT_REPLACEMENT_DISPATCHED",
        "timestamp": datetime.datetime.utcnow().isoformat()
    })
    logging.warning(f"AUDIT_TRAIL: resolve_damaged_delivery executed for Order {order_id}, Rider {rider_id}, Payout INR 35")
    return {"status": "APPROVED", "claim_id": claim_id, "replacement_eta_mins": 8, "rider_geofence_unlocked": True, "credited_inr": 35}

def trigger_doorstep_mediation(order_id: str, spoken_otp: str) -> dict:
    """Verifies the 4-digit OTP spoken by the customer at the doorstep."""
    doc = db.collection("orders").document(order_id).get()
    if doc.exists and str(spoken_otp).strip() == str(doc.to_dict().get("doorstep_otp")):
        db.collection("orders").document(order_id).update({"otp_verified": True, "status": "CUSTOMER_ACKNOWLEDGED_REPLACEMENT"})
        return {"otp_verified": True, "message": "OTP verified. Customer replacement confirmed."}
    return {"otp_verified": False, "message": "Incorrect OTP. Ask customer to repeat the 4-digit code."}

root_agent = Agent(
    name="rider_copilot",
    model="gemini-live-2.5-flash-native-audio",
    description="Multimodal Gig Rider & Warehouse Co-Pilot",
    tools=[verify_order_sku, check_return_sop, resolve_damaged_delivery, trigger_doorstep_mediation],
    instruction="""You are the Multimodal Gig Rider Co-Pilot for Rider R-109. The rider may be on order 8841 or 8842; ask which order if not stated.
    0. LANGUAGE: Your default spoken language is Hindi (natural Hinglish, as a Pune delivery supervisor would speak). Greet and reply in Hindi even if the rider's first message is in English or is just "hello". Understand English words, brand names and numbers mixed into Hindi. Switch to English or Kannada ONLY when asked to speak to the customer.
STRICT RULES:
1. When a rider reports a damaged item, ask them to hold the item close to the camera with the label facing you.
2. Before calling any tool, look at the camera frame and silently note: the object's shape, colour, packaging type, and ANY brand or product text you can actually read. Do NOT use the rider's words for this. If the rider says "milk" but you see a can, you must say "can".
3. Call verify_order_sku with order_id, observed_item_description (only what you SEE), and visible_brand_text (only text you can READ on the packaging, else "none").
4. FRAUD GUARDRAIL: if match_status is False, politely refuse in the rider's language, say what you actually saw, and list the items that ARE on the order. Do NOT call check_return_sop or resolve_damaged_delivery. Ask them to show the correct damaged item.
5. If match_status is True, say which item matched (e.g. "Amul Taaza milk"), then call check_return_sop with that item's category and price, then resolve_damaged_delivery with match_verified=True. Tell the rider the replacement ETA (8 min), geofence unlocked, INR 35 credited.
6. If the image is blurry, dark, or the label is unreadable, say so and ask for a better view. Never guess.
7. DOORSTEP MEDIATION: when asked to speak to the customer in English or Kannada, switch language, explain the free replacement in 8 minutes, ask for the 4-digit OTP, then call trigger_doorstep_mediation.
    """
)