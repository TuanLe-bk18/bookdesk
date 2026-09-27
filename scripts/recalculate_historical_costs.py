"""
Recalculate and synchronize historical jobs and provider statistics.
"""

import json
from pathlib import Path
from api.job_repository import get_job_repository
from api.services.cost_dashboard import CostDashboard

def main():
    repo = get_job_repository()
    d = CostDashboard(None, repo=repo)
    jobs = repo.get_all_jobs(limit=1000)
    print(f"Loaded {len(jobs)} jobs from repository.")

    # 1. Update each job's usage_stats_json in DB with resolved usage
    for j in jobs:
        usage, tech = d._resolve_job_usage_and_tech(j)
        j["usage_stats"] = usage
        j["technical_params"] = tech
        repo.save(j)

    # 2. Build updated provider metrics
    groups = {}
    for j in jobs:
        lp = f"{j.get('source_language', 'en')}→{j.get('target_language', 'vi')}"
        dt = j.get('profile_id', 'general')
        if dt == "auto":
            dt = "general"
        usage = j.get("usage_stats") or {}
        key = (j.get('provider') or 'gemini', lp, dt)
        if key not in groups:
            groups[key] = {
                "provider": key[0],
                "language_pair": key[1],
                "document_type": key[2],
                "success_count": 0,
                "failure_count": 0,
                "total_latency_ms": 0.0,
                "total_quality_score": 0.0,
                "total_cost_usd": 0.0,
                "total_input_tokens": 0,
                "total_output_tokens": 0,
                "total_thinking_tokens": 0,
            }
        g = groups[key]
        calls = usage.get('total_calls', 1)
        g['success_count'] += calls
        g['total_cost_usd'] = round(g['total_cost_usd'] + usage.get('total_cost_usd', 0.0), 4)
        g['total_input_tokens'] += usage.get('total_input_tokens', 0)
        g['total_output_tokens'] += usage.get('total_output_tokens', 0)
        g['total_thinking_tokens'] += usage.get('total_thinking_tokens', 0)
        g['total_latency_ms'] += usage.get('total_elapsed_seconds', 0.0) * 1000
        g['total_quality_score'] += 0.95 * calls

    stats_list = list(groups.values())
    stats_file = Path("data/provider_stats.json")
    stats_file.write_text(json.dumps(stats_list, indent=2), encoding="utf-8")
    print(f"Updated {stats_file} with {len(stats_list)} aggregated entries:")
    for entry in stats_list:
        print(f" - {entry['provider']} | {entry['language_pair']} | {entry['document_type']} | tokens: in={entry['total_input_tokens']:,}, out={entry['total_output_tokens']:,}, think={entry['total_thinking_tokens']:,} | cost=${entry['total_cost_usd']}")

if __name__ == "__main__":
    main()
