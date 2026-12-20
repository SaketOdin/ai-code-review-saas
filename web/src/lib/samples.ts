/** A small diff with a few planted problems, for trying the product in one click. */
export const SAMPLE_DIFF = `diff --git a/services/orders.py b/services/orders.py
index 3a1b2c4..9d8e7f6 100644
--- a/services/orders.py
+++ b/services/orders.py
@@ -1,9 +1,17 @@
 import requests

+PAYMENTS_TOKEN = "demo-token-not-real-12345"
+
 class OrderRepository:
     def __init__(self, conn):
         self.conn = conn

+    def find_by_customer(self, name, filters={}):
+        cur = self.conn.cursor()
+        cur.execute(f"SELECT id, total FROM orders WHERE customer = '{name}'")
+        return cur.fetchall()
+
     def get(self, order_id):
         cur = self.conn.cursor()
-        return cur.execute("SELECT id, total FROM orders WHERE id = %s", (order_id,)).fetchone()
+        rate = requests.get("https://fx.example.com/usd").json()
+        return cur.execute("SELECT id, total FROM orders WHERE id = %s", (order_id,)).fetchone(), rate
`;
