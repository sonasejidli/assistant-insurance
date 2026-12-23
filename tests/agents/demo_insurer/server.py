"""A stand-in for the MCP server of an insurer, with invented data. It is NOT part of the insurance assistant.

It offers the three tools that the agents may call on such a server (get_policy, get_claim_documents,
find_related_claims). The tests beside it start it as a command and talk to it over stdio, as the application would.
To look at it by hand, start it the same way from the MCP Inspector:  python tests/agents/demo_insurer/server.py

Every record here is made up. Never put data of a real customer into this file.
"""
from mcp.server import MCPServer

server = MCPServer("demo-insurer", log_level="CRITICAL")

POLICIES = {
    "AVT-0000123": {
        "policy_number": "AVT-0000123", "insurance_type": "compulsory motor third-party liability",
        "start": "2026-03-01", "end": "2027-02-28", "property_limit": "40000", "currency": "AZN", "deductible": None,
        "text": "İcbari sığorta şəhadətnaməsi № AVT-0000123. Üçüncü şəxslərin əmlakına dəyən zərər üzrə sığorta məbləği: 40 000 AZN.",
    },
    # A contract as a server of the simplest kind answers: the number and the text, and no term as a field of its own.
    "AVT-0000456": {
        "policy_number": "AVT-0000456",
        "text": "İcbari sığorta şəhadətnaməsi № AVT-0000456. Müqavilə 01.03.2026 tarixindən 28.02.2027 tarixinədək qüvvədədir. "
                "Üçüncü şəxslərin əmlakına dəyən zərər üzrə sığorta məbləği: 40 000 AZN.",
    },
    # The same kind of reply with another period, another limit and a deductible, all of them in the text.
    "AVT-0000789": {
        "policy_number": "AVT-0000789",
        "text": "Könüllü mülki məsuliyyət sığortası müqaviləsi № AVT-0000789. Müqavilə 15.05.2026 tarixindən 14.05.2027 "
                "tarixinədək qüvvədədir. Üçüncü şəxslərin əmlakına dəyən zərər üzrə sığorta məbləği: 25 000 AZN. "
                "Şərtsiz azadolma məbləği: 500 AZN.",
    },
}

# The documents filed for a claim, by the reference of the claim.
DOCUMENTS = {
    "UYDURMA-0001": [
        {"name": "Yol polisinin protokolu", "text": "12.11.2026-cı il tarixli protokol. Xəsarət alan yoxdur."},
        {"name": "Təmir smetası", "text": "Cəmi: 2 400 AZN."}],
}

# The earlier claims on a policy, by the number of the policy.
CLAIMS = {
    "AVT-0000123": [
        {"reference": "UYDURMA-0001", "event_date": "2026-06-03", "amount": "650", "currency": "AZN", "status": "paid"}],
}


@server.tool()
def get_policy(policy_number: str) -> dict:
    """The contract of a policy number. A number that is not known is answered with "found": false."""
    return POLICIES.get(policy_number, {"policy_number": policy_number, "found": False})


@server.tool()
def get_claim_documents(claim_reference: str) -> dict:
    """The documents filed for a claim. A reference that is not known has no documents."""
    return {"claim_reference": claim_reference, "documents": DOCUMENTS.get(claim_reference, [])}


@server.tool()
def find_related_claims(policy_number: str) -> dict:
    """Earlier claims on the same policy. A number that is not known has no claims."""
    return {"policy_number": policy_number, "claims": CLAIMS.get(policy_number, [])}


if __name__ == "__main__":
    server.run("stdio")
