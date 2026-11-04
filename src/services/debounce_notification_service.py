import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from src.routes.user_route import get_user_service
from src.configs import settings
from src.routes.session_route import get_session_service
from src.repositories.chatbot_token.beanie_chatbot_token_repository import BeanieChatbotTokenRepository
from src.repositories.chatbot_token.chatbot_token_repository import ChatbotTokenRepository
from src.enums.chatbot_type_enum import ChatbotTypeEnum
from src.models.chatbot_token.request.filter_chatbot_token_model import FilterChatbotTokenModel
from src.utils.form_text_gg_chat_api import FormatContentGgChatAPI
from src.utils.google_chat_webhook_util import GgChatWebhookUtil
from src.models.work_item.response.work_item_response_model import WorkItemResponse
from src.repositories.debounce_queue.debounce_queue_repository import DebounceQueueRepository
from src.services.session_service import SessionService
from src.repositories.shift_schedule.beanie_shift_schedule_repository import ShiftScheduleRepository, BeanieShiftScheduleRepository
from src.services.user_service import UserService
from src.models.session.request.filter_session_model import FilterSessionModel
from src.utils.datetime_util import DateTimeUtil
from src.models.shift_schedule.request.filter_shift_schedule_model import FilterAllShiftSchedulesModel
from src.enums.weekday_enum import WeekdayEnum
from src.enums.shift_schedule_status import ShiftScheduleStatus

logger = logging.getLogger(__name__)

WEEKDAYS = {
    0: WeekdayEnum.Monday,
    1: WeekdayEnum.Tuesday,
    2: WeekdayEnum.Wednesday,
    3: WeekdayEnum.Thursday,
    4: WeekdayEnum.Friday,
    5: WeekdayEnum.Saturday,
    6: WeekdayEnum.Sunday,
}
class DebouncedNotificationService:
    def __init__(self, chatbot_token_repo: ChatbotTokenRepository, debounce_queue_repository: DebounceQueueRepository,
                 shift_schedule_repository: ShiftScheduleRepository, session_service: SessionService, user_service: UserService):
        self.chatbot_token_repo = chatbot_token_repo
        self.debounce_queue_repository = debounce_queue_repository
        self.shift_schedule_repository = shift_schedule_repository
        self.session_service = session_service
        self.user_service = user_service

    async def flush_due(self):
        async for meta, entries in self.debounce_queue_repository.pop_due():
            try:
                if meta.get("type") == "bug":
                    await self._send_bug(meta, entries)
                elif meta.get("type") == "remind_checkin":
                    await self._remind_checkin(meta, entries)
                elif meta.get("type") == "remind_checkout":
                    await self._remind_checkout(meta, entries)
            except Exception:
                logger.exception(f"Failed to flush due due for {meta}")

    async def _send_bug(self, meta:dict, entries: list[dict]):
        item = WorkItemResponse.model_validate(meta["item"])
        if not item.project:
            return
        # old_item của entry đầu tiên = trạng thái trước khi bắt đầu chuỗi sửa
        old_item = WorkItemResponse.model_validate(entries[0]["old_item"])
        content = FormatContentGgChatAPI.build_bug_updated_message(
            meta["user_name"], item, old_item, [e["changed_fields"] for e in entries]
        )
        filter_chat_token = FilterChatbotTokenModel(
            offset=0, limit=100, type=[ChatbotTypeEnum.BUG], position=[f"PROJECT_{item.project}"]
        )
        tokens, _ = await self.chatbot_token_repo.get_list_chatbot_tokens(filter_chat_token)
        format_div = FormatContentGgChatAPI.format_html_gg(content)
        for token in tokens:
            GgChatWebhookUtil.call_webhook(format_div, token.space_id, token.key, token.token)

    async def setup_session_reminders(self):
        """Chạy 1h sáng mỗi ngày: đặt lịch nhắc checkin (giờ start) và checkout (giờ end) cho từng user theo ca làm hôm nay."""
        now = datetime.now(ZoneInfo(settings.TZ))
        users = await self.user_service.get_all_user()
        list_user_ids = [str(user.id) for user in users]
        if not list_user_ids:
            return

        filter_schedule = FilterAllShiftSchedulesModel(user_id=list_user_ids, weekday=WEEKDAYS[now.weekday()],
                                                       status=ShiftScheduleStatus.ACTIVE)
        list_shift_schedules = await self.shift_schedule_repository.get_all_shift_schedules(filter_schedule)

        # start_time / end_time của ca là mili giây tính từ 0h của ngày
        start_of_today = DateTimeUtil.get_start_time_today().timestamp()
        for schedule in list_shift_schedules:
            for remind_type, time_ms in (("remind_checkin", schedule.start_time), ("remind_checkout", schedule.end_time)):
                # send at = time + 30min (epoch giây)
                send_at = start_of_today + time_ms / 1000 + 30 * 60
                if send_at <= now.timestamp():
                    continue
                key = f"{remind_type}:{schedule.user_id}:{send_at}"
                meta = {"type": remind_type, "user_id": schedule.user_id}
                await self.debounce_queue_repository.schedule(key, {"time_ms": time_ms}, meta, send_at)
        logger.info("setup %s shift schedules for reminders", len(list_shift_schedules))

    async def _remind_checkin(self, meta: dict, entries: list[dict]):
        filters = FilterSessionModel(user_id=meta["user_id"], start_time=DateTimeUtil.get_start_time_today(), limit=1)
        await self.session_service.remind_checkin_schedule(filters)

    async def _remind_checkout(self, meta: dict, entries: list[dict]):
        filters = FilterSessionModel(user_id=meta["user_id"], start_time=DateTimeUtil.get_start_time_today(), limit=1)
        await self.session_service.remind_checkout_schedule(filters)

def build_debounced_notification_service() -> DebouncedNotificationService:
    return DebouncedNotificationService(BeanieChatbotTokenRepository(), DebounceQueueRepository(),
                                        BeanieShiftScheduleRepository(), get_session_service(), get_user_service())
