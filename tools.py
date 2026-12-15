
"""Validated business tools for Kurinji Tiffin Service."""

import csv
import json
from datetime import datetime
from pathlib import Path

from rag import PolicySearch


def _tool(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required
            }
        }
    }


TOOLS = [
    _tool(
        "get_order",
        "Look up one order: items, amount, status and how late it was.",
        {
            "order_id": {
                "type": "string",
                "description": "Order id such as KTS1004"
            }
        },
        ["order_id"]
    ),
    _tool(
        "check_pincode",
        "Check whether KTS delivers to a six-digit pincode and its fee.",
        {
            "pincode": {
                "type": "string",
                "description": "Six digit delivery pincode"
            }
        },
        ["pincode"]
    ),
    _tool(
        "search_policy",
        "Search KTS policy documents.",
        {
            "query": {
                "type": "string",
                "description": "Policy search query"
            }
        },
        ["query"]
    ),
    _tool(
        "calculate_refund",
        "Calculate a policy-based refund for a delivered order.",
        {
            "order_id": {"type": "string"},
            "reason": {
                "type": "string",
                "enum": ["late", "quality", "wrong_item"]
            }
        },
        ["order_id", "reason"]
    ),
    _tool(
        "issue_refund",
        "Issue an already calculated and approved refund.",
        {
            "order_id": {"type": "string"},
            "amount": {"type": "integer"}
        },
        ["order_id", "amount"]
    ),
    _tool(
        "escalate_to_human",
        "Escalate a complaint to a human supervisor.",
        {
            "order_id": {"type": "string"},
            "summary": {"type": "string"}
        },
        ["order_id", "summary"]
    )
]


class Toolbox:

    def __init__(self, data_dir="data", docs_dir="docs"):

        data_dir = Path(data_dir)

        # Load orders
        with (data_dir / "orders.csv").open(
            encoding="utf-8", newline=""
        ) as f:
            self.orders = {
                row["order_id"].strip().upper(): row
                for row in csv.DictReader(f)
            }

        # Load delivery zones
        with (data_dir / "zones.csv").open(
            encoding="utf-8", newline=""
        ) as f:
            self.zones = {
                row["pincode"].strip(): row
                for row in csv.DictReader(f)
            }

        # Load policy documents
        self.search = PolicySearch(docs_dir)

        self.refunds = []
        self.refund_quotes = {}
        self.escalations = []

    # --------------------------------------------------
    # ORDER LOOKUP
    # --------------------------------------------------

    def get_order(self, order_id):

        oid = str(order_id).strip().upper()
        row = self.orders.get(oid)

        if not row:
            return {"error": f"order {oid} not found"}

        late = None
        delivered = row["delivered_time"] or None

        if delivered:
            promised = datetime.strptime(
                row["promised_time"], "%H:%M"
            )
            actual = datetime.strptime(
                delivered, "%H:%M"
            )

            late = int(
                (actual - promised).total_seconds() // 60
            )

        return {
            "order_id": oid,
            "customer_id": row["customer_id"],
            "items": row["items"],
            "payment": row["payment"],
            "status": row["status"],
            "promised_time": row["promised_time"],
            "amount": int(row["amount"]),
            "delivered_time": delivered,
            "late_minutes": late
        }

    # --------------------------------------------------
    # PINCODE CHECK
    # --------------------------------------------------

    def check_pincode(self, pincode):

        pin = str(pincode).strip()

        if not (len(pin) == 6 and pin.isdigit()):
            return {"error": "pincode must have 6 digits"}

        row = self.zones.get(pin)

        if not row:
            return {
                "pincode": pin,
                "area": None,
                "distance_km": None,
                "serviceable": False,
                "delivery_fee": None
            }

        serviceable = (
            row["serviceable"].strip().lower()
            in {"yes", "true", "1"}
        )

        distance = row.get("distance_km", "").strip()
        fee = row.get("delivery_fee", "").strip()

        return {
            "pincode": pin,
            "area": row["area"],
            "distance_km": float(distance) if distance else None,
            "serviceable": serviceable,
            "delivery_fee": (
                int(fee) if serviceable and fee else None
            )
        }

    # --------------------------------------------------
    # POLICY SEARCH
    # --------------------------------------------------

    def search_policy(self, query):

        return {
            "query": query,
            "results": self.search.search(query, k=3)
        }

    # --------------------------------------------------
    # REFUND CALCULATION
    # --------------------------------------------------

    def calculate_refund(self, order_id, reason):

        order = self.get_order(order_id)

        if "error" in order:
            return order

        if order["status"] != "Delivered":
            return {
                "error": (
                    f"order {order['order_id']} is "
                    f"{order['status']}; only delivered "
                    "orders can be refunded"
                )
            }

        if reason == "late":

            late = order["late_minutes"] or 0

            percent = (
                50 if late >= 60
                else 25 if late >= 30
                else 0
            )

        elif reason == "quality":
            percent = 50

        elif reason == "wrong_item":
            percent = 100

        else:
            return {"error": "invalid refund reason"}

        refund = (
            order["amount"] * percent + 50
        ) // 100

        quote = {
            "order_id": order["order_id"],
            "reason": reason,
            "percent": percent,
            "refund": refund,
            "needs_approval": refund > 300
        }

        self.refund_quotes[order["order_id"]] = quote

        return quote

    # --------------------------------------------------
    # ISSUE REFUND
    # --------------------------------------------------

    def issue_refund(self, order_id, amount):

        oid = str(order_id).strip().upper()

        if oid not in self.orders:
            return {"error": f"order {oid} not found"}

        if any(
            refund["order_id"] == oid
            for refund in self.refunds
        ):
            return {"error": f"order {oid} already refunded"}

        quote = self.refund_quotes.get(oid)

        if not quote:
            return {
                "error": "refund must be calculated first"
            }

        if amount != quote["refund"]:
            return {
                "error": "refund amount does not match calculated amount"
            }

        if quote["needs_approval"]:
            return {
                "error": "supervisor approval required"
            }

        refund = {
            "order_id": oid,
            "amount": amount,
            "refund_id": "RF-" + oid
        }

        self.refunds.append(refund)

        return dict(refund)

    # --------------------------------------------------
    # HUMAN ESCALATION
    # --------------------------------------------------

    def escalate_to_human(self, order_id, summary):

        ticket = f"ESC-{len(self.escalations) + 1:03d}"

        result = {
            "ticket": ticket,
            "message": "A supervisor will call you within 2 hours."
        }

        self.escalations.append({
            "order_id": str(order_id).strip().upper(),
            "summary": summary,
            **result
        })

        return result

    # --------------------------------------------------
    # TOOL EXECUTION AND VALIDATION
    # --------------------------------------------------

    def call(self, name, arguments):

        specs = {
            item["function"]["name"]:
            item["function"]["parameters"]
            for item in TOOLS
        }

        if name not in specs:
            return {"error": f"unknown tool: {name}"}

        if isinstance(arguments, str):

            try:
                arguments = json.loads(arguments)

            except (json.JSONDecodeError, TypeError):
                return {
                    "error": "arguments are not valid JSON"
                }

        if not isinstance(arguments, dict):
            return {
                "error": "arguments are not valid JSON"
            }

        schema = specs[name]

        for arg in schema.get("required", []):

            if arg not in arguments:
                return {
                    "error": f"missing argument: {arg}"
                }

        props = schema["properties"]

        for arg, value in arguments.items():

            if arg not in props:
                return {
                    "error": f"unexpected argument: {arg}"
                }

            expected = props[arg]["type"]

            valid = (
                isinstance(value, str)
                if expected == "string"
                else isinstance(value, int)
                and not isinstance(value, bool)
            )

            if not valid:
                return {
                    "error": f"argument {arg} must be {expected}"
                }

            enum = props[arg].get("enum")

            if enum and value not in enum:
                return {
                    "error": (
                        f"{arg} must be one of: "
                        f"{', '.join(enum)}"
                    )
                }

        try:
            return getattr(self, name)(**arguments)

        except Exception as exc:
            return {
                "error": f"tool failed: {type(exc).__name__}"
            }
