# Plans and prices

The plans follow the *AqarPro Product and Commercial Blueprint v1*. The prices come from the blueprint; the **limits are a proposal** and still need the owner's approval. Nothing is charged online yet: there is no payment provider.

| Code | Name | For | QAR a month | QAR a year | Properties | Portals | Team | AI credits a week | Assistant messages a month | Meta ads |
|---|---|---|---|---|---|---|---|---|---|---|
| `freelancer-starter` | Freelancer Free | Freelancer | free | – | 3 | none | 1 | none | 100 | no |
| `pro` | Freelancer Advance | Freelancer | 199 | 1,990 | 25 | 1 | 1 | 10 | 300 | no |
| `freelancer-premium` | Freelancer Premium | Freelancer | 399 | 3,990 | 50 | 2 | 1 | 30 | 1,000 | yes |
| `agency-starter` | Agency Advance | Agency | 699 | 6,990 | 50 | 1 | 5 | 10 | 1,500 | no |
| `agency` | Agency Premium | Agency | 1,299 | 12,990 | 150 | 3 | 15 | 100 | 5,000 | yes |
| `enterprise` | Agency Custom | Agency | from 2,499 | agreed | agreed | all | agreed | agreed | agreed | yes |
| `developer` | Developer Custom | Developer | on request | agreed | agreed | all | agreed | agreed | agreed | yes |

The yearly price is ten months (two months free). Where the blueprint says *Optional* (portals on the Advance plans, AI on Agency Advance), the plan has one portal and 10 AI credits a week until add-ons exist.

## Rules

- Owners and freelancers start on Freelancer Free. Agencies and property managers start on Agency Advance. Developers cannot sign up on their own; AqarPro staff set them up on Developer Custom.
- A company can move only to a plan of its own kind. Only AqarPro staff can give Agency Custom or Developer Custom.
- A company chooses monthly or yearly billing when it changes plan. Yearly is refused for a plan without a yearly price.
- AI credits are one pool for the whole company. They renew every Sunday. Every member sees how many are used and left; owners also see who used them. Owners get one email at 75, 90 and 100 percent of the week's credits.
- Assistant messages renew with the monthly period.
- On a standard plan, 0 AI credits means none. On Agency Custom and Developer Custom, an empty limit means "agreed with the customer". A price of 0 means free, except on the custom plans, where it means "price on request".
- Staff change prices and limits at `/workspace/admin/plans`, or in the desk at **Aqar Subscription Plan**. The pricing page follows within about a minute.
- A migrate adds missing plans and does not overwrite values staff have changed. The one exception is the patch `blueprint_plans`, which runs once: it sets every plan to the blueprint, renames the plans, moves the companies of the retired plans (`starter` to Freelancer Free, `agency-professional` to Agency Premium) and then deletes the retired plans.

## Hiding the pricing page

Build the website with `NEXT_PUBLIC_PRICING_PAGE=hidden` to hide the pricing page while the prices are reviewed: the page answers 404 and its links leave the menus, the footer, the home page and the sitemap. To also keep the assistant from quoting prices, untick *Show on the pricing page* on the plans.

Code: `install.py` (`PLANS`), `utils/quotas.py`, `api/public.py` (`list_plans`), `api/billing.py`, `patches/v1_0/blueprint_plans.py`. Tests: `tests/test_plans.py`, `tests/test_quotas.py`.
