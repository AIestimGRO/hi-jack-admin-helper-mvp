"""Read-only projections shared by v1 and v3; no identity resolution here."""


def member_observations(conn,client_id):
    balance = conn.execute("SELECT COALESCE(SUM(amount),0) FROM jackcoin_ledger WHERE client_id=?",
                           (client_id,)).fetchone()[0]
    # Submission observations only: campaign versions, daily releases and
    # anti-cheat evidence must be normalized before rank qualification.
    stats = conn.execute("""
        SELECT COUNT(*) AS completed_submissions,
               COALESCE(SUM(CASE WHEN correct_count=max_correct_count THEN 1 ELSE 0 END),0) AS perfect_submissions
        FROM quiz_submissions
        WHERE client_id=? AND main_round_completed=1 AND max_correct_count>0
            AND is_duplicate=0 AND timed_out=0
    """, (client_id,)).fetchone()
    return {"jc_balance":int(balance),
            "recorded_completed_submissions":int(stats["completed_submissions"]),
            "recorded_perfect_submissions":int(stats["perfect_submissions"]),
            "rank_facts":None, "coverage":"recorded_submissions_not_unique_quizzes"}



def growth_observations(conn,client_id):
    # Compare actual first recorded valid-looking submission with fixed
    # attribution. A prior submission prevents claiming an existing player
    # as a new digital referral. Validity/identity review remains separate.
    row = conn.execute("""
        WITH direct AS (
            SELECT invited_client_id, created_at, qualified_at
            FROM referral_qualification_progress
            WHERE referrer_client_id=? AND invited_client_id<>?
        ), observations AS (
            SELECT d.invited_client_id, d.created_at, d.qualified_at,
                   MIN(julianday(s.created_at)) AS first_completed
            FROM direct d LEFT JOIN quiz_submissions s
              ON s.client_id=d.invited_client_id AND s.main_round_completed=1
              AND s.max_correct_count>0 AND s.is_duplicate=0 AND s.timed_out=0
            GROUP BY d.invited_client_id,d.created_at,d.qualified_at
        )
        SELECT COUNT(*) AS attributed,
               COALESCE(SUM(CASE WHEN qualified_at IS NOT NULL THEN 1 ELSE 0 END),0) AS legacy_qualified,
               COALESCE(SUM(CASE WHEN first_completed>julianday(created_at) THEN 1 ELSE 0 END),0) AS observed_after,
               COALESCE(SUM(CASE WHEN first_completed<=julianday(created_at) THEN 1 ELSE 0 END),0) AS observed_prior
        FROM observations
    """, (client_id,client_id)).fetchone()
    return {"attributed_direct":int(row["attributed"]),
            "legacy_qualified":int(row["legacy_qualified"]),
            "observed_first_completion_after_attribution":int(row["observed_after"]),
            "observed_completion_at_or_before_attribution":int(row["observed_prior"]),
            "coverage":"source_observations_not_unified_qualification",
            "rank_facts":None}

