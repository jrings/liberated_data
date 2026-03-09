import itertools
import os
import pickle
import requests

import pandas as pd

from loguru import logger as log
from simplekv.fs import FilesystemStore

REFRESH = False
DSTORE_FNAME = "datadump.pkl"
LAST_UPDATE = "2026-03-08"

try:
    with open(DSTORE_FNAME, "rb") as f:
        DSTORE = pickle.load(f)
except FileNotFoundError:
    log.warning(f"{DSTORE_FNAME} not found, starting with empty data store")
    DSTORE = {}


def make_request(url):
    log.debug(f"Querying {url}")
    response = requests.get(url)
    if response.status_code == 200:
        return response.json()
    else:
        log.warning(f"Error querying {url}: {response.status_code}")
        return None


def find_data(url):
    surl = url.replace("https://attains.epa.gov/attains-public/api/", "")
    if surl in DSTORE and not REFRESH:
        log.debug(f"Data for {url} already exists, skipping")
        return DSTORE[surl]
    else:
        data = make_request(url)
        DSTORE[surl] = data
        with open(DSTORE_FNAME, "wb") as f:
            pickle.dump(DSTORE, f)
        return data


def main():
    # Domain Names
    # without parameters, retrieve all possible domain names that can be queried
    url = "https://attains.epa.gov/attains-public/api/domains"
    domain_names = [d["domain"] for d in find_data(url)]

    for domain in domain_names:
        data = find_data(
            f"https://attains.epa.gov/attains-public/api/domains?domainName={domain}"
        )
        log.debug(f"Retrieved {len(data)} records for domain {domain}")

    state_codes = list(
        sorted(set([x["code"] for x in DSTORE["domains?domainName=OrgStateCode"]]))
    )

    org_id_codes = []
    # Assessment units - summary
    for state in state_codes:
        data = find_data(
            f"https://attains.epa.gov/attains-public/api/assessmentUnits?stateCode={state}"
        )
        if data or not len(data):
            log.warning(f"No data retrieved for assessment units in state {state}")
            continue
        log.debug(f"Retrieved {data['count']} assessment units in state {state}")

    # Assessments
    for state in state_codes:
        data = find_data(
            f"https://attains.epa.gov/attains-public/api/assessments?state={state}"
        )
        if not data or not len(data):
            log.warning(f"No data retrieved for assessments in state {state}")
            continue
        log.debug(f"Retrieved {data['count']} assessments in state {state}")

    # Actions
    for state in state_codes:
        data = find_data(
            f"https://attains.epa.gov/attains-public/api/actions?stateCode={state}"
        )
        if not data or not len(data):
            log.warning(f"No data retrieved for actions in state {state}")
            continue
        log.debug(f"Retrieved {data['count']} actions in state {state}")

    # There is also a plans endpoint that can only be queried by HUC,
    # which there are > 100000, so it would be very slow
    # A random saple showed that the data is contained in actions already most likely!Me

    for state in state_codes:
        ucode = f"assessmentUnits?stateCode={state}"
        org_id_codes.extend(
            [x["organizationIdentifier"] for x in DSTORE[ucode]["items"]]
        )
    org_id_codes = list(sorted(set(org_id_codes)))
    log.info(f"Found {len(org_id_codes)} organization identifiers")

    # Surveys
    for orgid in org_id_codes:
        data = find_data(
            f"https://attains.epa.gov/attains-public/api/surveys?organizationId={orgid}"
        )
        if not data or not len(data):
            log.warning(f"No data retrieved for surveys for organization {orgid}")
            continue
        log.debug(f"Retrieved {data['count']} surveys for organization {orgid}")

    # Metrics
    for orgid in org_id_codes:
        data = find_data(
            f"https://attains.epa.gov/attains-public/api/metrics?organizationId={orgid}"
        )
        if not data or not len(data):
            log.warning(f"No data retrieved for metrics for organization {orgid}")
            continue
        log.debug(f"Retrieved metrics for organization {orgid}")

    assessment_units_df = pd.DataFrame()
    for state in state_codes:
        for unit in DSTORE[f"assessmentUnits?stateCode={state}"]["items"]:
            org_id = unit["organizationIdentifier"]
            org_name = unit["organizationName"]
            org_type = unit["organizationTypeText"]
            au_df = pd.DataFrame(unit["assessmentUnits"])
            au_df["organizationIdentifier"] = org_id
            au_df["organizationName"] = org_name
            au_df["organizationTypeText"] = org_type
            au_df["stateCode"] = state
            assessment_units_df = pd.concat(
                [assessment_units_df, au_df], ignore_index=True
            )
    org_to_state_lk = (
        assessment_units_df.groupby("organizationIdentifier")
        .agg({"stateCode": "first"})
        .to_dict()["stateCode"]
    )

    assessments_df = pd.DataFrame(
        itertools.chain(*[DSTORE[f"assessments?state={state}"]["items"] for state in state_codes])
    )

    actions_df = pd.DataFrame()
    for state in state_codes:
        for unit in DSTORE[f"actions?stateCode={state}"]["items"]:
            org_id = unit["organizationIdentifier"]
            org_name = unit["organizationName"]
            org_type = unit["organizationTypeText"]
            ac_df = pd.DataFrame(unit["actions"])
            ac_df["organizationIdentifier"] = org_id
            ac_df["organizationName"] = org_name
            ac_df["organizationTypeText"] = org_type
            ac_df["stateCode"] = state
            actions_df = pd.concat([actions_df, ac_df], ignore_index=True)

    # Surveys
    surveys_df = pd.DataFrame()
    for org_id in org_id_codes:
        state = org_to_state_lk[org_id]
        for unit in DSTORE[f"surveys?organizationId={org_id}"]["items"]:
            org_name = unit["organizationName"]
            org_type = unit["organizationTypeText"]
            su_df = pd.DataFrame(unit["surveys"])
            su_df["organizationIdentifier"] = org_id
            su_df["organizationName"] = org_name
            su_df["organizationTypeText"] = org_type
            su_df["stateCode"] = state
            surveys_df = pd.concat([surveys_df, su_df], ignore_index=True)

    # Metrics
    metrics = []
    for org_id in org_to_state_lk.keys():
        metrics.extend(DSTORE[f"metrics?organizationId={org_id}"])
    metrics_df = pd.DataFrame(metrics)

    # Backfill assessments by organization identifier
    latest_year_lk = (
        assessments_df.groupby("organizationIdentifier")
        .agg({"reportingCycleText": "unique"})
        .to_dict()["reportingCycleText"]
    )
    latest_year_lk = {k: int(v[0]) for k, v in latest_year_lk.items()}
    for org_id in latest_year_lk.keys():
        state = org_to_state_lk[org_id]
        for year in range(latest_year_lk[org_id]-1, 2010, -1):
            data = find_data(
                f"https://attains.epa.gov/attains-public/api/assessments?organizationId={org_id}&reportingCycle={year}"
            )
            if not data or not len(data) or data.get("count", 0) == 0:
                log.warning(
                    f"No data retrieved for assessments for organization {org_id} in year {year}, moving to next org"
                )
                break
            log.debug(
                f"Retrieved {data['count']} assessments for organization {org_id} in year {year}"
            )
            for unit in data["items"]:
                unit["organizationIdentifier"] = org_id
                assessments_df = pd.concat(
                    [assessments_df, pd.DataFrame([unit])], ignore_index=True
                )

    if not os.path.exists(f"data/{LAST_UPDATE}"):
        os.makedirs(f"data/{LAST_UPDATE}")
    assessment_units_df.to_json(f"data/{LAST_UPDATE}/assessment_units.json", index=False)
    assessments_df.to_json(f"data/{LAST_UPDATE}/assessments.json", index=False)
    actions_df.to_json(f"data/{LAST_UPDATE}/actions.json", index=False)
    surveys_df.to_json(f"data/{LAST_UPDATE}/surveys.json", index=False)
    metrics_df.to_json(f"data/{LAST_UPDATE}/metrics.json", index=False)

if __name__ == "__main__":
    main()
