from google.cloud import firestore

db = firestore.Client()

# Wipe old test data so reruns are clean
for col in ["orders", "riders", "inventory", "claims"]:
    for d in db.collection(col).stream():
        d.reference.delete()

db.collection("orders").document("8841").set({
    "order_id": "8841",
    "rider_id": "R-109",
    "dark_store": "Hinjawadi_DarkStore_01",
    "status": "OUT_FOR_DELIVERY",
    "doorstep_otp": "4921",
    "otp_verified": False,
    "items": [
        {"sku": "AMUL-TAAZA-500", "name": "Amul Taaza Toned Milk 500 ml pouch",
         "must_match": ["amul", "taaza", "milk", "doodh"],
         "category": "Perishables", "price_inr": 54, "qty": 2},
        {"sku": "BRITANNIA-BREAD-400", "name": "Britannia Brown Bread 400 g",
         "must_match": ["britannia", "bread", "loaf"],
         "category": "Perishables", "price_inr": 45, "qty": 1},
        {"sku": "EGGS-6", "name": "Farm Fresh Eggs, 6 pieces",
         "must_match": ["egg", "eggs", "anda", "ande"],
         "category": "Perishables", "price_inr": 60, "qty": 1}
    ]
})

db.collection("orders").document("8842").set({
    "order_id": "8842",
    "rider_id": "R-109",
    "dark_store": "Hinjawadi_DarkStore_01",
    "status": "OUT_FOR_DELIVERY",
    "doorstep_otp": "3377",
    "otp_verified": False,
    "items": [
        {"sku": "LAYS-52", "name": "Lays Classic Salted Chips 52 g",
         "must_match": ["lays", "lay's", "chips"],
         "category": "Snacks", "price_inr": 20, "qty": 3},
        {"sku": "BOAT-EARBUDS", "name": "boAt Airdopes Earbuds",
         "must_match": ["boat", "airdopes", "earbuds", "earphones"],
         "category": "Electronics", "price_inr": 1299, "qty": 1}
    ]
})

db.collection("riders").document("R-109").set({
    "rider_id": "R-109", "name": "Rahul Sharma",
    "geofence_locked": True, "wallet_balance_inr": 420, "active_order": "8841"
})

db.collection("inventory").document("Hinjawadi_DarkStore_01").set({
    "store_name": "Hinjawadi Dark Store 01",
    "stock": {"AMUL-TAAZA-500": 48, "BRITANNIA-BREAD-400": 12, "EGGS-6": 30, "LAYS-52": 100, "BOAT-EARBUDS": 4},
    "replacement_riders_available": 3
})

print("Seeded: orders 8841 (3 items) and 8842 (2 items), rider R-109, inventory.")