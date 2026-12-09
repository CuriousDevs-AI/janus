"""The plans Janus offers. Prices are monthly, in paise, before GST; None is priced by agreement.

Limits are what a plan includes: companies and people (billing.service.check_room) and the
workspaces and Portfolio features in ENTITLEMENTS (billing.service.check_entitled), enforced when
`plan_limits` is on.
"""

from dataclasses import dataclass

GST_RATE = 18


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    tagline: str
    price_paise: int | None
    companies: int | None
    logins: int | None
    features: tuple[str, ...]


PLANS: tuple[Plan, ...] = (
    Plan(
        "free",
        "Free",
        "One company, to try Janus.",
        0,
        1,
        3,
        (
            "1 company",
            "Up to 3 people",
            "CRM & Sales, HR & People and Team Chat",
            "Janus rules: answers from your own figures",
            "Help by email",
        ),
    ),
    Plan(
        "startup",
        "Startup",
        "A founder with a few companies.",
        1_99_900,
        3,
        15,
        (
            "Up to 3 companies on one Portfolio",
            "Up to 15 people across them",
            "Every workspace: Finance, Operations, Projects, Support and IT",
            "Portfolio overview, analytics and group finance",
            "Janus Intelligence with your own AI key",
            "Weekly Portfolio email",
        ),
    ),
    Plan(
        "growth",
        "Growth",
        "A group that runs several businesses.",
        5_99_900,
        10,
        75,
        (
            "Up to 10 companies",
            "Up to 75 people across them",
            "Everything in Startup",
            "Compliance calendar, filing register and document renewals",
            "Red alerts by email and browser",
            "Board pack and six Portfolio roles",
            "Priority help",
        ),
    ),
    Plan(
        "enterprise",
        "Enterprise",
        "Large groups, with their own terms.",
        None,
        None,
        None,
        (
            "Companies and people as agreed",
            "Everything in Growth",
            "Help moving your records from Tally or Zoho Books",
            "A named success manager",
            "Invoices by bank transfer, on agreed terms",
        ),
    ),
)
BY_ID = {plan.id: plan for plan in PLANS}
ORDER = [plan.id for plan in PLANS]

# What a plan opens beyond what every plan has (CRM & Sales, HR & People, Team Chat and the
# Portfolio overview), as the plan cards above promise it: the key, its name in a refusal, and the
# first plan that includes it. Every plan after that one includes it too.
ENTITLEMENTS: dict[str, tuple[str, str]] = {
    "finance_accounting": ("Finance & Accounting", "startup"),
    "operations_inventory": ("Operations & Inventory", "startup"),
    "projects_delivery": ("Projects & Delivery", "startup"),
    "customer_support": ("Customer Support & Success", "startup"),
    "it_infrastructure": ("IT & Infrastructure", "startup"),
    "portfolio_analytics": ("Portfolio analytics", "startup"),
    "group_finance": ("Portfolio group finance", "startup"),
    "weekly_email": ("The weekly Portfolio email", "startup"),
    "compliance": ("The compliance calendar and filing register", "growth"),
    "red_alerts": ("Red alerts", "growth"),
    "board_pack": ("The board pack", "growth"),
    "portfolio_roles": ("Sharing the Portfolio with Portfolio roles", "growth"),
}


def includes(plan_id: str, key: str) -> bool:
    """Whether the plan includes the entitlement; a key outside ENTITLEMENTS is in every plan."""
    if key not in ENTITLEMENTS:
        return True
    order = ORDER.index(plan_id) if plan_id in BY_ID else 0
    return order >= ORDER.index(ENTITLEMENTS[key][1])


def first_plan(key: str) -> Plan:
    """The cheapest plan that includes the entitlement."""
    return BY_ID[ENTITLEMENTS[key][1]] if key in ENTITLEMENTS else PLANS[0]


# SAC for software offered as a service, on Janus's own tax invoices (to be confirmed with the CA).
SAC = "997331"

# GST state codes, for the place of supply.
STATES = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
}
