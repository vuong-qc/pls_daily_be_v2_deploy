import httpx
from src.configs import settings
from arq import cron
from arq.connections import RedisSettings
import logging
from src.constant.session_url_constant import SessionUrlEnum
from src.database import init_db, client
from src.services.debounce_notification_service import build_debounced_notification_service
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)
async def call_internal_api(api_url: str, task_name: str):
    headers = {
        "x-internal-key": settings.INTERNAL_API_KEY
    }
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(api_url, timeout=10.0, headers=headers)
            response.raise_for_status()
            logger.info("%s completed with status %s", task_name, response.status_code)
        except httpx.HTTPError:
            logger.exception("%s failed when calling internal API: %s", task_name, api_url)
            raise

# Đây là hàm chạy trong Worker
async def remind_forgot_checkout_task(ctx):
    logger.info("Bắt đầu gọi API nội bộ để lấy danh sách user quên checkout...")

    # URL nội bộ (ví dụ gọi trong cùng mạng LAN hoặc cùng Docker network)
    api_url = f'{settings.INTERNAL_API_URL}/{SessionUrlEnum.SESSIONS.value}/{SessionUrlEnum.REMIND_CHECKOUT.value}'
    await call_internal_api(api_url, "remind_forgot_checkout_task")

async def remind_checkin_task(ctx):
    logger.info('testing checkin...')
    api_url = f'{settings.INTERNAL_API_URL}/{SessionUrlEnum.SESSIONS.value}/{SessionUrlEnum.REMIND_CHECKIN.value}'
    await call_internal_api(api_url, "remind_checkin_task")

async def check_n_update_task(ctx):
    # query deadline < datetime current
    logger.info('testing check status task...')
    api_url = f'{settings.INTERNAL_API_URL}/task/{settings.SUB_DOMAIN_AUTO_UPDATE_TASK}'
    await call_internal_api(api_url, "check_n_update_task")

async def remind_submit_report(ctx):
    logger.info('testing submit report...')
    api_url = f'{settings.INTERNAL_API_URL}/reports/remind-submit'
    await call_internal_api(api_url, "remind_submit_report")
# Gửi các thông báo (update candidate / interview) đã hết thời gian debounce: mỗi 10s
async def flush_debounced_noti_task(ctx):
    await ctx["debounced_noti_service"].flush_due()

# 1h sáng mỗi ngày: đặt lịch nhắc checkin/checkout theo ca làm của từng user
async def setup_session_reminders_task(ctx):
    await ctx["debounced_noti_service"].setup_session_reminders()
    logger.info('setup session reminders...')


async def startup(ctx):
    await init_db()  # worker cần kết nối Mongo để lấy chatbot token
    ctx["debounced_noti_service"] = build_debounced_notification_service()

async def shutdown(ctx):
    await client.close()


class WorkerSettings:
    functions = []
    redis_settings = RedisSettings(host=settings.REDIS_HOST, port=settings.REDIS_PORT)
    on_startup = startup
    on_shutdown = shutdown
    # Định nghĩa lịch Cronjob
    cron_jobs = [
        # 1. Thông báo check-in: 9 giờ 30 phút, từ Thứ 2 (1) đến Thứ 6 (5)
        cron(remind_checkin_task, hour=settings.HOUR_CHECKIN_REMIND, minute=settings.MINUTE_CHECKIN_REMIND, weekday=settings.WEEKDAY_REMIND, ),
        # cron(remind_checkin_task, second=0),


        # 2. Thông báo quên checkout: 23 giờ 00 phút, tất cả các ngày trong tuần
        cron(remind_forgot_checkout_task, hour=settings.HOUR_CHECKOUT_REMIND, minute=settings.MINUTE_CHECKOUT_REMIND, weekday=settings.WEEKDAY_REMIND),
        cron(remind_forgot_checkout_task, hour=18, minute=30,
             weekday=settings.WEEKDAY_REMIND),

        # cron(remind_forgot_checkout_task, second=0)

        cron(check_n_update_task,hour=0, minute=0),

        # remind submit report at 20h sunday
        cron(remind_submit_report, hour=settings.HOUR_REMIND_REPORT, minute=settings.MINUTE_REMIND_REPORT, weekday=settings.DAY_REMIND_REPORT),

        cron(flush_debounced_noti_task, second=set(range(0, 60, 10))),

        cron(setup_session_reminders_task, hour=1, minute=0),
    ]
