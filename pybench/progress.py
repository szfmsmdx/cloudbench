"""Output coverage, throughput and length accounting shared by live and final reports."""
from dataclasses import dataclass
from datetime import datetime, timezone


def elapsed_seconds(run):
    start = datetime.fromisoformat(run['started_at'].replace('Z', '+00:00'))
    end = (datetime.fromisoformat(run['finished_at'].replace('Z', '+00:00'))
           if run.get('finished_at') else datetime.now(timezone.utc))
    return max(.001, (end - start).total_seconds())


@dataclass
class ProgressTotals:
    completed: int = 0
    success: int = 0
    covered: int = 0
    tokens: int = 0
    checked: int = 0
    matched: int = 0

    def record(self, sample):
        self.completed += 1
        if sample['status'] != 'ok':
            return
        self.success += 1
        n = sample.get('completion_tokens')
        if n is not None:
            self.covered += 1
            self.tokens += n
            if sample.get('requested_output_tokens') is not None:
                self.checked += 1
                self.matched += n == sample['requested_output_tokens']

    @property
    def known_total_output(self):
        return self.tokens if self.success > 0 and self.covered == self.success else None

    def for_window(self, seconds):
        total = self.known_total_output
        return dict(completed=self.completed, success=self.success, failed=self.completed - self.success,
                    success_rate=round(100 * self.success / self.completed, 1) if self.completed else None,
                    output_token_coverage=self.covered, output_length_checked=self.checked,
                    output_length_matched=self.matched, request_tps=round(self.success / seconds, 2),
                    output_tps=round(total / seconds, 2) if total is not None else None)

    def summary(self, run):
        return self.for_window(elapsed_seconds(run))
