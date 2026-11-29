"""本地/获准运行环境的分页对账入口；默认只读，周期复用既有发现任务。"""
import json
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from stable.services.result_coverage import reconcile_result_coverage


class Command(BaseCommand):
    help = '对账公开赛程四层结果；默认影子，只在 --apply 和独立开关同时开启时补登记'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--event-id', type=int, action='append', dest='event_ids')
        parser.add_argument('--after-id', type=int, default=0)
        parser.add_argument('--limit', type=int, default=100)

    def handle(self, *args, **options):
        if options['event_ids'] and any(i <= 0 for i in options['event_ids']):
            raise CommandError('event-id must be positive')
        if options['after_id'] < 0 or not 1 <= options['limit'] <= 100:
            raise CommandError('after-id must be nonnegative; limit must be 1..100')
        result=reconcile_result_coverage(now=timezone.now(),apply=options['apply'],event_ids=options['event_ids'],
            after_id=options['after_id'],limit=options['limit'])
        self.stdout.write(json.dumps(result,ensure_ascii=False,sort_keys=True))
