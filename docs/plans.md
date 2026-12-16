# Plans and prices

The prices are the suggested Qatar launch prices of the AqarPro product plan. The **limits are a proposal** and still need approval. Nothing is charged online.

| Code | Name | For | QAR a month | Properties | Portals | Team | AI credits | Assistant messages | Meta ads | Pricing page |
|---|---|---|---|---|---|---|---|---|---|---|
| `starter` | Starter | Owner | 179 | 3 | 1 | 1 | 5 | 300 | no | shown |
| `agency-starter` | Agency Starter | Agency | from 499 | 25 | 1 | 3 | 50 | 1,500 | no | shown |
| `agency-professional` | Agency Professional | Agency | from 999 | 75 | 2 | 10 | 150 | 4,000 | yes | shown |
| `agency` | Agency Business | Agency | from 1,999 | 200 | 3 | 25 | 500 | 10,000 | yes | shown |
| `enterprise` | Enterprise | Agency | from 4,000 | agreed | all | agreed | agreed | agreed | yes | shown |
| `freelancer-starter` | Freelancer Starter | Freelancer | free | 3 | 1 | 1 | 5 | 300 | no | hidden |
| `pro` | Freelancer Pro | Freelancer | from 149 | 25 | 2 | 1 | 50 | 1,500 | yes | hidden |
| `freelancer-premium` | Freelancer Premium | Freelancer | from 349 | 50 | 3 | 1 | 100 | 3,000 | yes | hidden |

The freelancer plans stay hidden until independent brokers can join.

## Rules

- A new landlord starts on `starter`. A new agency, developer or property manager starts on `agency-starter`.
- A company can move only to a plan of its own kind. Only AqarPro staff can give Enterprise.
- An empty limit means "agreed with the customer". A price of 0 means free.
- Staff change prices and limits at `/workspace/admin/plans`, or in the desk at **Aqar Subscription Plan**. The pricing page follows within about a minute.
- A migrate adds missing plans and does not overwrite values staff have changed.

Code: `install.py` (`PLANS`), `utils/quotas.py`, `api/public.py` (`list_plans`), `patches/v1_0/qatar_plan_prices.py`. Tests: `tests/test_plans.py`.
