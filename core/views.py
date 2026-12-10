import json
import logging
import random
import re
import string
import threading
import time as _time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import Decimal
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.contrib import messages
from .models import ConferenceRegistration, IMGCFeedingConfig, OnlineGiving, NewsletterSubscriber, Testimony

logger = logging.getLogger(__name__)

# ============================================================================
# @dcitygatechurch YouTube Live Broadcast Integration
# ============================================================================
TCGC_YOUTUBE_CHANNEL_ID = 'UCCBbW2sdzT1ocV5YeNAhbqw'
TCGC_YOUTUBE_HANDLE = '@dcitygatechurch'
TCGC_YOUTUBE_CHANNEL_URL = 'https://www.youtube.com/@dcitygatechurch'

_LATEST_SERMON_CACHE = {
    'timestamp': 0,
    'data': None,
}


def _fetch_latest_sermon_info():
    """
    Fetches the latest published sermon/message from the TCGC backend API.
    Cached for 10 minutes to maintain lightning-fast response times.
    """
    global _LATEST_SERMON_CACHE
    now = _time.time()
    if _LATEST_SERMON_CACHE['data'] and (now - _LATEST_SERMON_CACHE['timestamp'] < 600):
        return _LATEST_SERMON_CACHE['data']

    endpoints = [
        'http://127.0.0.1:8000/api/messages/?ordering=-date_preached',
        'http://127.0.0.1:8000/api/messages/',
        'https://tcgc.thecitygatechurch.org/api/messages/?ordering=-date_preached',
        'https://tcgc.thecitygatechurch.org/api/messages/',
    ]
    headers = {
        'User-Agent': 'TCGC-Web/1.0',
        'Accept': 'application/json',
    }
    for url in endpoints:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=4) as res:
                data = json.loads(res.read().decode('utf-8'))
                results = data.get('results') if isinstance(data, dict) else (data if isinstance(data, list) else None)
                if results and len(results) > 0:
                    latest = results[0]
                    title = latest.get('title')
                    speaker = latest.get('speaker')
                    artwork = latest.get('image_url') or latest.get('image') or latest.get('thumbnail')
                    full_title = f"{title} — {speaker}" if (speaker and title) else (title or 'The CityGate Church Broadcast')
                    result = {
                        'title': full_title,
                        'short_title': title or 'The CityGate Church Broadcast',
                        'speaker': speaker or '',
                        'thumbnail_url': artwork or '/static/images/current_broadcast_thumb.jpg',
                    }
                    _LATEST_SERMON_CACHE['data'] = result
                    _LATEST_SERMON_CACHE['timestamp'] = now
                    return result
        except Exception as e:
            logger.debug(f"Latest sermon fetch error from {url}: {e}")
            continue

    return _LATEST_SERMON_CACHE.get('data')


_DEFAULT_YOUTUBE_DATA = {
    'channel_id': TCGC_YOUTUBE_CHANNEL_ID,
    'channel_handle': TCGC_YOUTUBE_HANDLE,
    'channel_url': TCGC_YOUTUBE_CHANNEL_URL,
    'is_live': False,
    'video_id': 'PiXjqQR-r3o',
    'video_title': 'The CityGate Church Live Broadcast',
    'thumbnail_url': '/static/images/current_broadcast_thumb.jpg',
    'thumbnail': '/static/images/current_broadcast_thumb.jpg',
    'embed_url': 'https://www.youtube-nocookie.com/embed/PiXjqQR-r3o?autoplay=1&rel=0&enablejsapi=1',
    'channel_embed_url': f'https://www.youtube-nocookie.com/embed/live_stream?channel={TCGC_YOUTUBE_CHANNEL_ID}&autoplay=1&rel=0&enablejsapi=1',
    'watch_url': 'https://www.youtube.com/watch?v=PiXjqQR-r3o',
    'recent_videos': [],
}

_YOUTUBE_LIVE_CACHE = {
    'timestamp': 0,
    'refreshing': False,
    'data': dict(_DEFAULT_YOUTUBE_DATA),
}

# ============================================================================
# Citygate Radio Mixlr Live Broadcast Integration
# ============================================================================
TCGC_MIXLR_CHANNEL_SLUG = 'dcitygatechurch'
TCGC_MIXLR_USER_ID = 4288116
TCGC_MIXLR_EMBED_URL = 'https://dcitygatechurch.mixlr.com/embed'
TCGC_MIXLR_CHANNEL_URL = 'https://dcitygatechurch.mixlr.com'

_DEFAULT_MIXLR_DATA = {
    'channel_name': 'Citygate Radio',
    'username': 'dcitygatechurch',
    'is_live': False,
    'title': 'The CityGate Church Live Broadcast',
    'thumbnail_url': '/static/images/current_broadcast_thumb.jpg',
    'stream_url': 'https://listen.mixlr.com/d0f784be72d6e96ef254f2a5b696a9bd',
    'listener_count': 1,
    'heart_count': 0,
    'started_at': None,
    'seconds_since_start': 0,
    'embed_url': TCGC_MIXLR_EMBED_URL,
    'channel_url': TCGC_MIXLR_CHANNEL_URL,
}

_MIXLR_LIVE_CACHE = {
    'timestamp': 0,
    'refreshing': False,
    'data': dict(_DEFAULT_MIXLR_DATA),
}


def _refresh_mixlr_cache_sync():
    """Fetches real-time status from Mixlr API and direct AAC/MP3 live audio stream."""
    global _MIXLR_LIVE_CACHE
    try:
        req = urllib.request.Request(
            f'https://api.mixlr.com/users/{TCGC_MIXLR_CHANNEL_SLUG}',
            headers={'User-Agent': 'Mozilla/5.0'}
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            is_live = bool(data.get('is_live'))
            title = None
            thumb_url = None
            listener_count = 1
            heart_count = 0
            started_at = None
            seconds_since_start = 0
            stream_url = _DEFAULT_MIXLR_DATA.get('stream_url')

            bcast_ids = data.get('broadcast_ids') or []
            if bcast_ids:
                stream_url = f'https://listen.mixlr.com/{bcast_ids[0]}'
                b_url = f'https://api.mixlr.com/broadcasts/{bcast_ids[0]}'
                try:
                    req_b = urllib.request.Request(b_url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req_b, timeout=3) as resp_b:
                        b_data = json.loads(resp_b.read().decode('utf-8'))
                        if b_data.get('title'):
                            title = b_data['title']
                        listener_count = b_data.get('listener_count', 1) or 1
                        heart_count = b_data.get('heart_count', 0) or 0
                        started_at = b_data.get('started_at')
                        seconds_since_start = int(b_data.get('seconds_since_start', 0) or 0)
                        if seconds_since_start > 0:
                            _MIXLR_LIVE_CACHE['start_timestamp'] = _time.time() - seconds_since_start
                except Exception as b_err:
                    logger.debug(f"Mixlr broadcast detail fetch error: {b_err}")
            elif not is_live:
                seconds_since_start = 0
                _MIXLR_LIVE_CACHE['start_timestamp'] = None

            # Also verify via channel_view API if available
            try:
                cv_url = f'https://apicdn.mixlr.com/v3/channel_view/{TCGC_MIXLR_CHANNEL_SLUG}'
                cv_req = urllib.request.Request(cv_url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(cv_req, timeout=3) as cv_res:
                    cv_data = json.loads(cv_res.read().decode('utf-8'))
                    ch_attrs = cv_data.get('data', {}).get('attributes', {})
                    if ch_attrs.get('artwork_url'):
                        thumb_url = ch_attrs['artwork_url']
                    elif ch_attrs.get('media', {}).get('artwork', {}).get('image', {}).get('large'):
                        thumb_url = ch_attrs['media']['artwork']['image']['large']

                    for inc in cv_data.get('included', []):
                        if inc.get('type') == 'broadcast':
                            attrs = inc.get('attributes', {})
                            if attrs.get('progressive_stream_url'):
                                stream_url = attrs['progressive_stream_url']
                            if attrs.get('title'):
                                title = attrs['title']
                            break
                        elif inc.get('type') == 'event' and not thumb_url:
                            attrs = inc.get('attributes', {})
                            if attrs.get('artwork_url'):
                                thumb_url = attrs['artwork_url']
            except Exception as cv_err:
                logger.debug(f"Mixlr channel_view fetch error: {cv_err}")

            yt_info = get_youtube_live_info()

            if is_live:
                # If YouTube is currently live, synchronize title and thumbnail with live video broadcast
                if yt_info.get('is_live'):
                    if yt_info.get('video_title'):
                        title = yt_info['video_title']
                    if yt_info.get('thumbnail_url'):
                        thumb_url = yt_info['thumbnail_url']
            else:
                # When off air, dynamically showcase the latest published teaching/sermon title & flyer
                sermon = _fetch_latest_sermon_info()
                if sermon:
                    if sermon.get('title'):
                        title = sermon['title']
                    if sermon.get('thumbnail_url'):
                        thumb_url = sermon['thumbnail_url']

            # Next fallback: latest YouTube broadcast metadata
            if not title and yt_info.get('video_title'):
                title = yt_info['video_title']
            if not thumb_url and yt_info.get('thumbnail_url'):
                thumb_url = yt_info['thumbnail_url']

            # Final fallbacks
            if not title:
                title = 'The CityGate Church Live Broadcast'
            if not thumb_url:
                thumb_url = '/static/images/current_broadcast_thumb.jpg'

            _MIXLR_LIVE_CACHE['data'] = {
                'channel_name': 'Citygate Radio',
                'username': 'dcitygatechurch',
                'is_live': bool(is_live),
                'title': title,
                'thumbnail_url': thumb_url,
                'stream_url': stream_url,
                'listener_count': listener_count,
                'heart_count': heart_count,
                'started_at': started_at,
                'seconds_since_start': seconds_since_start,
                'embed_url': TCGC_MIXLR_EMBED_URL,
                'channel_url': TCGC_MIXLR_CHANNEL_URL,
            }
            _MIXLR_LIVE_CACHE['timestamp'] = _time.time()
    except Exception as e:
        logger.warning(f"Mixlr cache refresh error: {e}")
    finally:
        _MIXLR_LIVE_CACHE['refreshing'] = False


def _get_computed_mixlr_data():
    data = dict(_MIXLR_LIVE_CACHE.get('data') or _DEFAULT_MIXLR_DATA)
    start_ts = _MIXLR_LIVE_CACHE.get('start_timestamp')
    if data.get('is_live') and start_ts:
        data['seconds_since_start'] = max(0, int(_time.time() - start_ts))
    elif not data.get('is_live'):
        data['seconds_since_start'] = 0
    return data


def get_mixlr_live_info(force_refresh=False):
    """
    Returns cached Citygate Radio Mixlr info immediately (0ms blocking).
    Triggers background refresh if older than 60 seconds.
    """
    global _MIXLR_LIVE_CACHE
    now = _time.time()

    if force_refresh:
        _refresh_mixlr_cache_sync()
        return _get_computed_mixlr_data()

    if (now - _MIXLR_LIVE_CACHE.get('timestamp', 0) > 60) and not _MIXLR_LIVE_CACHE.get('refreshing'):
        _MIXLR_LIVE_CACHE['refreshing'] = True
        threading.Thread(target=_refresh_mixlr_cache_sync, daemon=True).start()

    return _get_computed_mixlr_data()


def api_live_audio(request):
    """JSON API endpoint returning real-time Citygate Radio Mixlr broadcast info."""
    force = request.GET.get('force') in ['1', 'true']
    info = get_mixlr_live_info(force_refresh=force)
    return JsonResponse(info)

# ============================================================================
# Image & Glory Conference (IMGC) Registration Constants & Helpers
# ============================================================================
CAMP_COORDINATOR_PHONE = "+2347065213082"       # Camp Coordinator (+234 706 521 3082 / 07065213082)
KITCHEN_COORDINATOR_PHONE = "+2347032055268"   # Kitchen Coordinator (+234 703 205 5268 / 07032055268)

CAMPING_DISPATCH_PHONE = CAMP_COORDINATOR_PHONE
CAMPING_DISPATCH_PHONE_ALT = KITCHEN_COORDINATOR_PHONE
LUNCH_DISPATCH_PHONE = KITCHEN_COORDINATOR_PHONE


def _generate_imgc_code(attendance_mode, feeding_subscription):
    """
    Generate unique random conference registration reference code (from TCGC_BACKEND):
    - IMGC-CAMP-XXXXX (Camping & Accommodation)
    - IMGC-MEAL-XXXXX (Non-Camping + Full Feeding: Lunch & Dinner)
    - IMGC-LUNCH-XXXXX (Non-Camping + Lunch Only)
    - IMGC-STREAM-XXXXX (Online Streamer)
    - IMGC-REG-XXXXX (Non-Camping General)
    """
    if attendance_mode == 'camping':
        prefix = 'IMGC-CAMP-'
    elif feeding_subscription == 'lunch_dinner':
        prefix = 'IMGC-MEAL-'
    elif feeding_subscription == 'lunch_only':
        prefix = 'IMGC-LUNCH-'
    elif attendance_mode == 'online':
        prefix = 'IMGC-STREAM-'
    else:
        prefix = 'IMGC-REG-'

    while True:
        random_num = ''.join(random.choices(string.digits, k=5))
        code = f"{prefix}{random_num}"
        if not ConferenceRegistration.objects.filter(registration_code=code).exists():
            return code


def _forward_registration_to_backend(payload):
    """
    Forwards an IMGC registration payload to the main TCGC_BACKEND running on port 8000
    or via the public endpoint, storing it in PostgreSQL imgc_registrations table.
    """
    import requests
    endpoints = [
        'http://127.0.0.1:8000/api/v1/imgc/register/',
        'http://127.0.0.1:8000/imgc/register/',
        'https://tcgc.thecitygatechurch.org/api/v1/imgc/register/',
        'https://tcgc.thecitygatechurch.org/imgc/register/',
    ]
    headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'TCGC-Website-Sync/1.0',
    }
    for url in endpoints:
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=4)
            if resp.status_code in [200, 201]:
                return resp.json()
            elif resp.status_code == 400:
                try:
                    return resp.json()
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"[BACKEND_SYNC_FAIL] {url}: {e}")
            continue
    return None


def _send_imgc_confirmation_email_sync(registration_id):
    """
    Send an automated HTML confirmation email to the attendee upon registration (runs in background thread).
    """
    try:
        from django.core.mail import EmailMultiAlternatives
        from django.conf import settings

        registration = ConferenceRegistration.objects.filter(id=registration_id).first()
        if not registration:
            return

        subject = f"Registration Confirmed: Image & Glory Conference 2026 [{registration.registration_code}]"
        action_html = ""
        action_text = ""

        if registration.requires_code_dispatch and registration.dispatch_phone_target:
            clean_phone = registration.dispatch_phone_target.replace('+', '').replace(' ', '').replace('-', '')
            clean_phone_alt = CAMPING_DISPATCH_PHONE_ALT.replace('+', '').replace(' ', '').replace('-', '')
            if registration.attendance_mode == 'camping':
                desk_name = "Camping & Accommodation Desk"
                fee_line = f" Expected Camp Fee: ₦{registration.amount_paid:,.2f} (5 Days Camping Stay & Feeding)." if (registration.amount_paid and registration.amount_paid > 0) else ""
                dispatch_desc = f"To finalize your Camp Accommodation and Feeding Allocation,{fee_line} please send your registration code to either of the camp desks via WhatsApp."
                wa_msg = (
                    f"Hello TCGC Protocol & Registration Team, my name is {registration.first_name} {registration.surname}. "
                    f"I have registered for Image & Glory Conference 2026 (IMGC 2026) as a CAMPER. "
                    f"My Registration Code is: {registration.registration_code}. "
                    f"Feeding Plan: {registration.get_feeding_subscription_display()}.{fee_line} "
                    f"Phone: {registration.phone_number}. Please verify my accommodation and feeding reservation."
                )
                encoded_msg = urllib.parse.quote(wa_msg)
                wa_link = f"https://wa.me/{clean_phone}?text={encoded_msg}"
                wa_link_alt = f"https://wa.me/{clean_phone_alt}?text={encoded_msg}"

                action_text = (
                    f"\nIMPORTANT NEXT STEP:\n{dispatch_desc}\nSend your code ({registration.registration_code}) to:\n"
                    f"• Camp Coordinator: {CAMP_COORDINATOR_PHONE} ({wa_link})\n"
                    f"• Kitchen Coordinator: {KITCHEN_COORDINATOR_PHONE} ({wa_link_alt})\n"
                )
                action_html = f"""
                <div style="background-color: #F0FDF4; border: 1px solid #86EFAC; border-radius: 8px; padding: 18px 20px; margin: 24px 0; text-align: center;">
                    <h3 style="color: #15803D; margin-top: 0; font-size: 16px;">📲 Important Next Step ({desk_name})</h3>
                    <p style="color: #166534; font-size: 14px; line-height: 1.5; margin-bottom: 16px;">{dispatch_desc}</p>
                    <div style="margin-bottom: 10px;">
                        <a href="{wa_link}" target="_blank" style="background-color: #25D366; color: #000000; font-weight: bold; font-size: 14px; text-decoration: none; padding: 12px 24px; border-radius: 24px; display: inline-block;">
                            Camp Coordinator (07065213082)
                        </a>
                    </div>
                    <div>
                        <a href="{wa_link_alt}" target="_blank" style="background-color: #128C7E; color: #FFFFFF; font-weight: bold; font-size: 14px; text-decoration: none; padding: 12px 24px; border-radius: 24px; display: inline-block;">
                            Kitchen Coordinator (07032055268)
                        </a>
                    </div>
                </div>
                """
            else:
                desk_name = "Meal & Feeding Ticket Desk"
                plan_summary = registration.get_feeding_summary()
                fee_line = ""
                if registration.amount_paid and registration.amount_paid > 0:
                    fee_line = f" Expected Meal Fee: ₦{registration.amount_paid:,.2f} ({registration.feeding_days or 'All 5 Days'})."
                dispatch_desc = f"To confirm your {plan_summary},{fee_line} please send your registration code to either of our registration & meal desks via WhatsApp."
                wa_msg = (
                    f"Hello TCGC Protocol & Registration Team, my name is {registration.first_name} {registration.surname}. "
                    f"I have registered for Image & Glory Conference 2026 (IMGC 2026) (TCGC Service Team / Day Attendee with {plan_summary}). "
                    f"My Registration Code is: {registration.registration_code}.{fee_line} "
                    f"Phone: {registration.phone_number}. Please verify my meal subscription."
                )
                encoded_msg = urllib.parse.quote(wa_msg)
                wa_link = f"https://wa.me/{clean_phone}?text={encoded_msg}"
                wa_link_alt = f"https://wa.me/{clean_phone_alt}?text={encoded_msg}"

                action_text = (
                    f"\nIMPORTANT NEXT STEP:\n{dispatch_desc}\nSend your code ({registration.registration_code}) to:\n"
                    f"• Desk 1: {registration.dispatch_phone_target} ({wa_link})\n"
                    f"• Desk 2: {CAMPING_DISPATCH_PHONE_ALT} ({wa_link_alt})\n"
                )
                action_html = f"""
                <div style="background-color: #F0FDF4; border: 1px solid #86EFAC; border-radius: 8px; padding: 18px 20px; margin: 24px 0; text-align: center;">
                    <h3 style="color: #15803D; margin-top: 0; font-size: 16px;">📲 Important Next Step ({desk_name})</h3>
                    <p style="color: #166534; font-size: 14px; line-height: 1.5; margin-bottom: 16px;">{dispatch_desc}</p>
                    <div style="margin-bottom: 10px;">
                        <a href="{wa_link}" target="_blank" style="background-color: #25D366; color: #000000; font-weight: bold; font-size: 14px; text-decoration: none; padding: 12px 24px; border-radius: 24px; display: inline-block;">
                            Camp Coordinator (07065213082)
                        </a>
                    </div>
                    <div>
                        <a href="{wa_link_alt}" target="_blank" style="background-color: #128C7E; color: #FFFFFF; font-weight: bold; font-size: 14px; text-decoration: none; padding: 12px 24px; border-radius: 24px; display: inline-block;">
                            Kitchen Coordinator (07032055268)
                        </a>
                    </div>
                </div>
                """

        worker_fee_email_row = ""
        worker_fee_text_row = ""
        if registration.amount_paid and registration.amount_paid > 0:
            worker_fee_text_row = f"\nTotal Amount to Pay: ₦{registration.amount_paid:,.2f} ({registration.feeding_days or 'All 5 Days'})\n"
            worker_fee_email_row = f"""
            <tr style="background-color: #F0FDF4;">
                <td class="label" style="color: #166534; font-weight: bold;">Amount to Pay</td>
                <td class="val" style="color: #166534; font-weight: bold; font-size: 15px;">₦{registration.amount_paid:,.2f} ({registration.feeding_days or 'All 5 Days'})</td>
            </tr>
            """

        text_content = f"""Dear {registration.first_name} {registration.surname},

Thank you for registering for Image & Glory Conference 2026 powered by The CityGate Church, Ibadan!

REGISTRATION DETAILS:
------------------------------------------
Registration Code: {registration.registration_code}
Attendee Name: {registration.first_name} {registration.surname}
Email: {registration.email}
Phone: {registration.phone_number}
Location: {registration.city}, {registration.country}
Mode of Attendance: {registration.get_attendance_mode_display()}
Feeding Plan: {registration.get_feeding_summary()}{worker_fee_text_row}
------------------------------------------
{action_text}

We look forward to an unforgettable spiritual feast and divine transformation in the presence of God.

Warm regards,
The CityGate Church, Ibadan
https://thecitygatechurch.org
"""

        html_content = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; background-color: #F8FAFC; margin: 0; padding: 20px; color: #334155; }}
.card {{ max-width: 600px; margin: 0 auto; background: #FFFFFF; border-radius: 12px; border: 1px solid #E2E8F0; padding: 32px 24px; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
.header {{ text-align: center; border-bottom: 2px solid #F1F5F9; padding-bottom: 20px; margin-bottom: 24px; }}
.title {{ color: #8B1E2E; font-size: 22px; font-weight: 800; margin: 0 0 6px; }}
.sub {{ color: #64748B; font-size: 14px; margin: 0; }}
.pass {{ background-color: #F8FAFC; border: 2px dashed #CBD5E1; border-radius: 8px; text-align: center; padding: 18px; margin: 20px 0; }}
.code {{ font-family: monospace; font-size: 24px; font-weight: bold; color: #8B1E2E; letter-spacing: 2px; }}
.table {{ width: 100%; border-collapse: collapse; margin: 20px 0; font-size: 14px; }}
.table td {{ padding: 10px 4px; border-bottom: 1px solid #F1F5F9; }}
.table td.label {{ color: #64748B; width: 40%; font-weight: 500; }}
.table td.val {{ color: #0F172A; font-weight: 600; }}
.footer {{ text-align: center; font-size: 12px; color: #94A3B8; margin-top: 24px; border-top: 1px solid #F1F5F9; padding-top: 16px; }}
</style>
</head>
<body>
<div class="card">
    <div class="header">
        <h1 class="title">Image & Glory Conference 2026</h1>
        <p class="sub">Powered by The CityGate Church, Ibadan</p>
    </div>
    <p style="font-size: 15px; line-height: 1.5; color: #0F172A;">
        Dear <strong>{registration.first_name} {registration.surname}</strong>,
    </p>
    <p style="font-size: 14px; line-height: 1.6; color: #334155;">
        Glory to God! Your registration for <strong>Image & Glory Conference 2026</strong> has been received successfully. Below is your official registration summary and unique reference code.
    </p>
    <div class="pass">
        <div style="font-size: 11px; text-transform: uppercase; color: #64748B; font-weight: bold; letter-spacing: 1px; margin-bottom: 4px;">Your Registration Code</div>
        <div class="code">{registration.registration_code}</div>
        <div style="font-size: 12px; color: #0F172A; margin-top: 6px; font-weight: 600;">{registration.get_attendance_mode_display()} • {registration.get_feeding_summary()}</div>
    </div>
    {action_html}
    <table class="table">
        <tr><td class="label">Attendee Name</td><td class="val">{registration.first_name} {registration.surname}</td></tr>
        <tr><td class="label">Email Address</td><td class="val">{registration.email}</td></tr>
        <tr><td class="label">Phone Number</td><td class="val">{registration.phone_number}</td></tr>
        <tr><td class="label">Location</td><td class="val">{registration.city}, {registration.country}</td></tr>
        <tr><td class="label">Designation</td><td class="val">{registration.get_designation_display()}</td></tr>
        <tr><td class="label">Attendance Mode</td><td class="val">{registration.get_attendance_mode_display()}</td></tr>
        <tr><td class="label">Feeding Plan</td><td class="val">{registration.get_feeding_summary()}</td></tr>
        {worker_fee_email_row}
    </table>
    <p style="font-size: 14px; line-height: 1.6; color: #334155;">
        We eagerly anticipate your participation in this life-transforming conference. May God enrich and bless your spiritual journey!
    </p>
    <div class="footer">
        <p style="margin: 0 0 4px;">© 2026 The CityGate Church, Ibadan. All Rights Reserved.</p>
        <p style="margin: 0;"><a href="https://thecitygatechurch.org" style="color: #8B1E2E; text-decoration: none;">thecitygatechurch.org</a></p>
    </div>
</div>
</body>
</html>
"""

        from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@thecitygatechurch.org') or 'noreply@thecitygatechurch.org'
        email = EmailMultiAlternatives(
            subject=subject,
            body=text_content,
            from_email=from_email,
            to=[registration.email],
        )
        email.attach_alternative(html_content, "text/html")
        email.send(fail_silently=True)
        logger.info(f"[IMGC_EMAIL] Confirmation email sent successfully to {registration.email}")
    except Exception as e:
        logger.debug(f"[IMGC_EMAIL_SKIPPED] {e}")


def _send_imgc_confirmation_email(registration):
    """Non-blocking background dispatch for IMGC confirmation email."""
    threading.Thread(
        target=_send_imgc_confirmation_email_sync,
        args=(registration.id,),
        daemon=True,
    ).start()


def _refresh_youtube_cache_sync():
    """Fetches @dcitygatechurch live status, latest stream, and thumbnail in the background."""
    global _YOUTUBE_LIVE_CACHE
    try:
        current_data = dict(_YOUTUBE_LIVE_CACHE.get('data') or _DEFAULT_YOUTUBE_DATA)
        live_url = f'{TCGC_YOUTUBE_CHANNEL_URL}/live'
        headers = {
            'User-Agent': (
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/120.0.0.0 Safari/537.36'
            )
        }

        is_live = False
        vid = None
        title = None

        # 1. Check if actively live
        try:
            req = urllib.request.Request(live_url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as res:
                html = res.read().decode('utf-8', errors='ignore')
                can = re.findall(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([a-zA-Z0-9_-]{11})">', html)
                if can and can[0] != 'otbTOpTpSpY':
                    vid = can[0]
                    is_live = ('"isLive":true' in html or '"isLiveNow":true' in html or '"isLiveContent":true' in html or ('"status":"LIVE"' in html and 'LIVE_STREAM_OFFLINE' not in html))
                    meta_title = re.findall(r'<meta name="title" content="([^"]+)">', html)
                    if meta_title:
                        title = meta_title[0].replace('&amp;', '&').replace('&#39;', "'").replace('&quot;', '"')
        except Exception as live_err:
            logger.debug(f'YouTube /live check skipped: {live_err}')

        # 2. If no active live stream found, check /streams tab for the latest stream broadcast
        if not vid:
            try:
                streams_url = f'{TCGC_YOUTUBE_CHANNEL_URL}/streams'
                req_streams = urllib.request.Request(streams_url, headers=headers)
                with urllib.request.urlopen(req_streams, timeout=8) as res_s:
                    html_s = res_s.read().decode('utf-8', errors='ignore')
                    raw_vids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html_s)
                    valid_vids = [v for v in raw_vids if v != 'otbTOpTpSpY']
                    if valid_vids:
                        vid = valid_vids[0]
            except Exception as streams_err:
                logger.debug(f'YouTube /streams check skipped: {streams_err}')

        # 3. Fallback to default verified broadcast ID
        if not vid:
            vid = _DEFAULT_YOUTUBE_DATA['video_id']

        # 4. Fetch title via oEmbed
        try:
            oembed_url = f'https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json'
            with urllib.request.urlopen(oembed_url, timeout=3) as oresp:
                odata = json.loads(oresp.read().decode('utf-8'))
                title = odata.get('title')
        except Exception:
            pass

        if not title:
            title = current_data.get('video_title') or _DEFAULT_YOUTUBE_DATA['video_title']

        thumb_url = f'https://i.ytimg.com/vi/{vid}/maxresdefault.jpg'

        current_data.update({
            'channel_id': TCGC_YOUTUBE_CHANNEL_ID,
            'channel_handle': TCGC_YOUTUBE_HANDLE,
            'channel_url': TCGC_YOUTUBE_CHANNEL_URL,
            'is_live': is_live,
            'video_id': vid,
            'video_title': title,
            'thumbnail_url': thumb_url,
            'thumbnail': thumb_url,
            'embed_url': f'https://www.youtube-nocookie.com/embed/{vid}?autoplay=1&rel=0&enablejsapi=1',
            'channel_embed_url': f'https://www.youtube-nocookie.com/embed/live_stream?channel={TCGC_YOUTUBE_CHANNEL_ID}&autoplay=1&rel=0&enablejsapi=1',
            'watch_url': f'https://www.youtube.com/watch?v={vid}',
        })

        # Also populate recent_videos from /streams
        recent = []
        try:
            streams_url = f'{TCGC_YOUTUBE_CHANNEL_URL}/streams'
            req_streams = urllib.request.Request(streams_url, headers=headers)
            with urllib.request.urlopen(req_streams, timeout=8) as res_s:
                html_s = res_s.read().decode('utf-8', errors='ignore')
                raw_vids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html_s)
                seen = set()
                unique_vids = []
                for v in raw_vids:
                    if v != 'otbTOpTpSpY' and v not in seen:
                        seen.add(v)
                        unique_vids.append(v)

                for r_vid in unique_vids[:6]:
                    recent.append({
                        'video_id': r_vid,
                        'title': 'The CityGate Church Broadcast',
                        'thumbnail': f'https://i.ytimg.com/vi/{r_vid}/hqdefault.jpg',
                        'thumbnail_url': f'https://i.ytimg.com/vi/{r_vid}/maxresdefault.jpg',
                        'embed_url': f'https://www.youtube-nocookie.com/embed/{r_vid}?autoplay=1&rel=0&enablejsapi=1',
                        'watch_url': f'https://www.youtube.com/watch?v={r_vid}',
                    })
        except Exception as rec_err:
            logger.debug(f'Recent streams fetch skipped: {rec_err}')

        if recent:
            current_data['recent_videos'] = recent

        _YOUTUBE_LIVE_CACHE['data'] = current_data
        _YOUTUBE_LIVE_CACHE['timestamp'] = _time.time()
    except Exception as e:
        logger.debug(f'Background YouTube live check skipped: {e}')
        _YOUTUBE_LIVE_CACHE['timestamp'] = _time.time()
    finally:
        _YOUTUBE_LIVE_CACHE['refreshing'] = False


def get_youtube_live_info(force_refresh=False):
    """
    Returns cached @dcitygatechurch YouTube info immediately (0ms blocking on page navigations)
    and triggers a background refresh thread if cache is older than 5 minutes.
    """
    global _YOUTUBE_LIVE_CACHE
    now = _time.time()

    if force_refresh:
        _refresh_youtube_cache_sync()
        return _YOUTUBE_LIVE_CACHE['data']

    if (now - _YOUTUBE_LIVE_CACHE.get('timestamp', 0) > 300) and not _YOUTUBE_LIVE_CACHE.get('refreshing'):
        _YOUTUBE_LIVE_CACHE['refreshing'] = True
        threading.Thread(target=_refresh_youtube_cache_sync, daemon=True).start()

    return _YOUTUBE_LIVE_CACHE['data']


def api_live_video(request):
    """JSON API endpoint returning real-time @dcitygatechurch YouTube live broadcast info."""
    force = request.GET.get('force') in ['1', 'true']
    info = get_youtube_live_info(force_refresh=force)
    return JsonResponse(info)


def _is_christmas_effect_enabled():
    from django.core.cache import cache
    ck = 'tcgc_web_christmas_effect_v1'
    cached = cache.get(ck)
    if cached is not None:
        return bool(cached)
    enabled = True
    try:
        req = urllib.request.Request(
            'https://tcgc.thecitygatechurch.org/api/christmas-effect/',
            headers={'User-Agent': 'TCGC-Web/1.0'},
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if isinstance(data, dict) and 'enabled' in data:
                enabled = bool(data['enabled'])
    except Exception:
        pass
    cache.set(ck, enabled, timeout=45)
    return enabled


def home(request):
    if request.method == 'POST' and request.POST.get('form_type') == 'give_online':
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()
        email = request.POST.get('email', '').strip()
        phone_country_code = request.POST.get('phone_country_code', '+234').strip() or '+234'
        phone_number = request.POST.get('phone_number', '').strip()

        if first_name and last_name and email and phone_number:
            OnlineGiving.objects.create(
                first_name=first_name,
                last_name=last_name,
                email=email,
                phone_country_code=phone_country_code,
                phone_number=phone_number,
            )
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'status': 'success',
                    'message': f'Thank you, {first_name}! Your online giving details have been received.'
                })
            messages.success(request, f'Thank you, {first_name}! Your online giving details have been received.')
            return redirect('home')
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'status': 'error', 'message': 'Please fill in all required fields.'}, status=400)
            messages.error(request, 'Please fill in all required fields.')

    youtube_live_info = get_youtube_live_info()
    return render(request, 'home.html', {
        'active_page': 'home',
        'youtube_live_info': youtube_live_info,
        'youtube_live_json': json.dumps(youtube_live_info),
        'christmas_effect_enabled': _is_christmas_effect_enabled(),
    })


def registration(request):
    """
    Image & Glory Conference 2026 Registration View.
    Integrates the full backend business logic of https://tcgc.thecitygatechurch.org/imgc/
    inside the TCGC Figma Registration form design.
    """
    feeding_config = IMGCFeedingConfig.get_config()

    if request.method == 'POST':
        surname = request.POST.get('surname', '').strip()
        first_name = request.POST.get('first_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        phone_country_code = request.POST.get('phone_country_code', '+234').strip() or '+234'
        raw_phone = request.POST.get('phone_number', '').strip()
        gender = request.POST.get('gender', '').strip().lower()
        age_range = request.POST.get('age_range', '').strip()
        designation = request.POST.get('designation', '').strip()
        other_designation = request.POST.get('other_designation', '').strip()
        city = request.POST.get('city', '').strip()
        state = request.POST.get('state', '').strip()
        country = request.POST.get('country', 'Nigeria').strip() or 'Nigeria'

        # Support both `is_first_time` (from /imgc/) and `first_time_attending`
        is_first_time_raw = (
            request.POST.get('is_first_time')
            or request.POST.get('first_time_attending')
            or 'no'
        ).strip().lower()
        is_first_time = is_first_time_raw in ['yes', 'true', '1']

        # Normalize attendance mode (`camping`, `non_camping`, `online`)
        raw_mode = request.POST.get('attendance_mode', 'camping').strip()
        mode_map = {
            'onsite_camp': 'camping',
            'camping': 'camping',
            'physical_day': 'non_camping',
            'non_camping': 'non_camping',
            'virtual_streaming': 'online',
            'online': 'online',
        }
        attendance_mode = mode_map.get(raw_mode, raw_mode or 'camping')

        feeding_subscription = request.POST.get('feeding_subscription', 'none').strip()
        special_notes = (
            request.POST.get('special_notes')
            or request.POST.get('expectation')
            or ''
        ).strip()

        # Format phone number with country code if needed
        if raw_phone:
            if raw_phone.startswith('+'):
                phone_number = raw_phone
            elif raw_phone.startswith('0') and phone_country_code == '+234':
                phone_number = f"{phone_country_code}{raw_phone[1:]}"
            else:
                phone_number = f"{phone_country_code}{raw_phone}"
        else:
            phone_number = ''

        # Validation (matching TCGC_BACKEND /imgc/)
        errors = {}
        if not surname:
            errors['surname'] = 'Surname is required'
        if not first_name:
            errors['first_name'] = 'First name is required'
        if not email or '@' not in email:
            errors['email'] = 'A valid email address is required'
        if not raw_phone:
            errors['phone_number'] = 'Phone number is required'
        if not gender:
            errors['gender'] = 'Please select your gender'
        if not age_range:
            errors['age_range'] = 'Please select your age range'
        if not designation:
            errors['designation'] = 'Please select your designation'
        if not city:
            errors['city'] = 'City is required'
        if not country:
            errors['country'] = 'Country is required'
        if not attendance_mode:
            errors['attendance_mode'] = 'Please select your mode of attendance'

        # Duplicate registration prevention (check email & last 10 digits of phone number)
        existing_reg = None
        if not errors.get('email') and email:
            existing_reg = ConferenceRegistration.objects.filter(email__iexact=email).first()

        if not existing_reg and not errors.get('phone_number') and phone_number:
            clean_digits = ''.join(c for c in phone_number if c.isdigit())
            if len(clean_digits) >= 10:
                last_10 = clean_digits[-10:]
                existing_reg = ConferenceRegistration.objects.filter(phone_number__endswith=last_10).first()
            else:
                existing_reg = ConferenceRegistration.objects.filter(phone_number__iexact=phone_number).first()

        if existing_reg:
            if not existing_reg.registration_code:
                existing_reg.registration_code = _generate_imgc_code(
                    existing_reg.attendance_mode, existing_reg.feeding_subscription
                )
                existing_reg.save(update_fields=['registration_code'])
            dup_msg = (
                f"You have already registered for IMGC 2026! "
                f"Your registration code is {existing_reg.registration_code}. "
                f"Duplicate registrations with the same email or phone number are not permitted."
            )
            errors['duplicate'] = dup_msg
            if email and existing_reg.email.lower() == email.lower():
                errors['email'] = f"An attendee is already registered with this email ({existing_reg.registration_code})."
            else:
                errors['phone_number'] = f"An attendee is already registered with this phone number ({existing_reg.registration_code})."

        # Validate feeding subscription according to attendance mode
        if attendance_mode == 'camping':
            if feeding_subscription not in ['lunch_dinner', 'lunch_only', 'none']:
                feeding_subscription = 'lunch_dinner'
        elif attendance_mode == 'non_camping':
            if feeding_subscription not in ['lunch_dinner', 'lunch_only', 'none']:
                feeding_subscription = 'none'
        else:  # online
            feeding_subscription = 'none'

        feeding_days = request.POST.get('feeding_days', '').strip()
        if feeding_subscription == 'lunch_only':
            if not feeding_days or feeding_days.lower() in ('all', 'all days', 'all_days'):
                feeding_days = 'All Days'
        elif feeding_subscription == 'lunch_dinner':
            feeding_days = 'All Days'
        else:
            feeding_days = ''

        feeding_disabled = bool(getattr(feeding_config, 'disable_feeding', False))
        if feeding_disabled:
            feeding_subscription = 'none'
            feeding_days = ''

        if errors:
            first_err_msg = errors.get('duplicate') or next(iter(errors.values()), 'Please check your input and try again.')
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
                return JsonResponse({
                    'status': 'error',
                    'success': False,
                    'message': first_err_msg,
                    'errors': errors,
                    'existing_code': existing_reg.registration_code if existing_reg else None,
                    'redirect_url': (
                        reverse('registration_confirmation', kwargs={'registration_code': existing_reg.registration_code})
                        if existing_reg else None
                    ),
                }, status=400)
            return render(request, 'registration.html', {
                'active_page': 'events',
                'errors': errors,
                'form_data': request.POST,
                'existing_code': existing_reg.registration_code if existing_reg else None,
                'camping_phone': CAMPING_DISPATCH_PHONE,
                'lunch_phone': LUNCH_DISPATCH_PHONE,
                'service_team_daily_cost': feeding_config.service_team_daily_cost,
                'feeding_disabled': feeding_disabled,
            })

        # Compute dynamic feeding fee for TCGC Service Team (`church_worker` + `lunch_only`)
        calculated_amount = Decimal('0.00')
        if attendance_mode == 'camping':
            calculated_amount = Decimal('13000.00')
        elif designation == 'church_worker' and feeding_subscription == 'lunch_only':
            if not feeding_days or feeding_days.strip().lower() in ('all', 'all days', 'all 5 days', 'all_days'):
                days_count = 5
            else:
                days_list = [d.strip() for d in feeding_days.split(',') if d.strip()]
                days_count = len(days_list) if days_list else 5
            calculated_amount = Decimal(days_count) * feeding_config.service_team_daily_cost

        # Determine WhatsApp dispatch requirements
        requires_dispatch = False
        target_phone = None

        if attendance_mode == 'camping':
            requires_dispatch = True
            target_phone = CAMPING_DISPATCH_PHONE
        elif feeding_subscription in ['lunch_dinner', 'lunch_only']:
            requires_dispatch = True
            target_phone = CAMPING_DISPATCH_PHONE

        # Get client IP & user agent
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip_address = x_forwarded_for.split(',')[0].strip()
        else:
            ip_address = request.META.get('REMOTE_ADDR')
        user_agent = request.META.get('HTTP_USER_AGENT', '')

        # Forward registration to TCGC_BACKEND (PostgreSQL imgc_registrations on port 8000)
        backend_payload = {
            'surname': surname,
            'first_name': first_name,
            'email': email,
            'phone_country_code': phone_country_code,
            'phone_number': phone_number,
            'gender': gender,
            'age_range': age_range,
            'designation': designation,
            'other_designation': other_designation,
            'city': city,
            'state': state,
            'country': country,
            'is_first_time': 'yes' if is_first_time else 'no',
            'attendance_mode': attendance_mode,
            'feeding_subscription': feeding_subscription,
            'feeding_days': feeding_days,
            'special_notes': special_notes,
            'amount_paid': float(calculated_amount),
        }

        backend_res = _forward_registration_to_backend(backend_payload)

        # Check if backend reported duplicate
        if backend_res and not backend_res.get('success') and backend_res.get('existing_code'):
            existing_code = backend_res.get('existing_code')
            dup_msg = backend_res.get('message') or f"You have already registered for IMGC 2026! Your code is {existing_code}."
            errors['duplicate'] = dup_msg
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
                return JsonResponse({
                    'status': 'error',
                    'success': False,
                    'message': dup_msg,
                    'errors': errors,
                    'existing_code': existing_code,
                    'redirect_url': reverse('registration_confirmation', kwargs={'registration_code': existing_code}),
                }, status=400)
            return render(request, 'registration.html', {
                'active_page': 'events',
                'errors': errors,
                'form_data': request.POST,
                'existing_code': existing_code,
                'camping_phone': CAMPING_DISPATCH_PHONE,
                'lunch_phone': LUNCH_DISPATCH_PHONE,
                'service_team_daily_cost': feeding_config.service_team_daily_cost,
            })

        # Official registration code from backend if available, or generate local code
        if backend_res and backend_res.get('registration_code'):
            registration_code = backend_res['registration_code']
        else:
            registration_code = _generate_imgc_code(attendance_mode, feeding_subscription)

        # Save or update in ConferenceRegistration (maps directly to imgc_registrations)
        reg_obj, _ = ConferenceRegistration.objects.update_or_create(
            registration_code=registration_code,
            defaults={
                'surname': surname,
                'first_name': first_name,
                'email': email,
                'phone_number': phone_number,
                'gender': gender,
                'age_range': age_range,
                'designation': designation,
                'other_designation': other_designation,
                'city': city,
                'state': state,
                'country': country,
                'is_first_time': is_first_time,
                'attendance_mode': attendance_mode,
                'feeding_subscription': feeding_subscription,
                'feeding_days': feeding_days,
                'amount_paid': calculated_amount,
                'special_notes': special_notes,
                'requires_code_dispatch': requires_dispatch,
                'dispatch_phone_target': target_phone,
                'ip_address': ip_address,
                'user_agent': user_agent,
            }
        )

        # Send automated confirmation email if backend was not reachable
        if not backend_res or not backend_res.get('success'):
            _send_imgc_confirmation_email(reg_obj)

        confirmation_url = reverse('registration_confirmation', kwargs={'registration_code': reg_obj.registration_code})

        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({
                'status': 'success',
                'success': True,
                'message': f'Registration complete! Your Registration Code is {reg_obj.registration_code}. Redirecting to your confirmation slip...',
                'registration_code': reg_obj.registration_code,
                'amount_to_pay': float(calculated_amount),
                'redirect_url': confirmation_url,
            })

        return redirect('registration_confirmation', registration_code=reg_obj.registration_code)

    return render(request, 'registration.html', {
        'active_page': 'events',
        'form_data': {},
        'errors': {},
        'camping_phone': CAMPING_DISPATCH_PHONE,
        'lunch_phone': LUNCH_DISPATCH_PHONE,
        'service_team_daily_cost': feeding_config.service_team_daily_cost,
        'feeding_disabled': bool(getattr(feeding_config, 'disable_feeding', False)),
    })


def registration_confirmation(request, registration_code):
    """
    IMGC 2026 Registration Confirmation Page with unique pass code,
    WhatsApp Desk 1 & Desk 2 dispatch links, Service Team fee breakdown, and printable slip.
    """
    feeding_config = IMGCFeedingConfig.get_config()
    reg = get_object_or_404(ConferenceRegistration, registration_code=registration_code)

    # Ensure camping fee (₦13,000.00 for 5 days) is explicitly populated if zero or unset
    if reg.attendance_mode == 'camping' and (not reg.amount_paid or reg.amount_paid <= 0):
        reg.amount_paid = Decimal('13000.00')
        reg.save(update_fields=['amount_paid'])

    whatsapp_url = None
    whatsapp_url_alt = None
    whatsapp_url_camp = None
    whatsapp_url_kitchen = None

    clean_camp_phone = CAMP_COORDINATOR_PHONE.replace('+', '').replace(' ', '').replace('-', '')
    clean_kitchen_phone = KITCHEN_COORDINATOR_PHONE.replace('+', '').replace(' ', '').replace('-', '')

    if reg.requires_code_dispatch or reg.attendance_mode == 'camping' or (reg.amount_paid and reg.amount_paid > 0):
        if reg.attendance_mode == 'camping':
            fee_note = f"\n💳 Total Camping Fee: *₦{reg.amount_paid:,.2f}* (5 Days Stay & Feeding)" if (reg.amount_paid and reg.amount_paid > 0) else ""
            if reg.amount_paid and reg.amount_paid > 0 and feeding_config.account_number:
                fee_note += f"\n🏦 Transfer Account: {feeding_config.bank_name} - {feeding_config.account_number} ({feeding_config.account_name})"
            
            # Camp Coordinator (07065213082) Message
            msg_camp = (
                f"Hello TCGC Camp Coordinator,\n\n"
                f"My name is {reg.first_name} {reg.surname}.\n"
                f"I have registered for Image & Glory Conference 2026 (IMGC 2026) as a CAMPER.\n\n"
                f"📋 Registration Code: *{reg.registration_code}*\n"
                f"🍽️ Feeding Plan: *{reg.get_feeding_summary()}*{fee_note}\n"
                f"📞 Phone: {reg.phone_number}\n"
                f"📍 Location: {reg.city}, {reg.country}\n\n"
                f"Please verify my camp accommodation reservation and payment. Thank you!"
            )
            whatsapp_url_camp = f"https://wa.me/{clean_camp_phone}?text={urllib.parse.quote(msg_camp)}"

            # Kitchen Coordinator (07032055268) Message
            msg_kitchen = (
                f"Hello TCGC Kitchen Coordinator,\n\n"
                f"My name is {reg.first_name} {reg.surname}.\n"
                f"I have registered for Image & Glory Conference 2026 (IMGC 2026) as a CAMPER.\n\n"
                f"📋 Registration Code: *{reg.registration_code}*\n"
                f"🍽️ Feeding Plan: *{reg.get_feeding_summary()}*{fee_note}\n"
                f"📞 Phone: {reg.phone_number}\n\n"
                f"Please verify my conference feeding allocation and payment. Thank you!"
            )
            whatsapp_url_kitchen = f"https://wa.me/{clean_kitchen_phone}?text={urllib.parse.quote(msg_kitchen)}"
        else:
            plan_summary = reg.get_feeding_summary()
            fee_note = ""
            if reg.amount_paid and reg.amount_paid > 0:
                fee_note = f"\n💳 Amount to Pay: *₦{reg.amount_paid:,.2f}* ({reg.feeding_days or 'All 5 Days'})"
                if feeding_config.account_number:
                    fee_note += f"\n🏦 Transfer Account: {feeding_config.bank_name} - {feeding_config.account_number} ({feeding_config.account_name})"
            
            # Kitchen Coordinator (07032055268) Message
            msg_kitchen = (
                f"Hello TCGC Kitchen Coordinator,\n\n"
                f"My name is {reg.first_name} {reg.surname}.\n"
                f"I have registered for Image & Glory Conference 2026 (IMGC 2026) (TCGC Service Team / Day Attendee).\n\n"
                f"📋 Registration Code: *{reg.registration_code}*\n"
                f"🍽️ Meal Plan: *{plan_summary}*{fee_note}\n"
                f"📞 Phone: {reg.phone_number}\n\n"
                f"Please verify my meal ticket subscription and payment. Thank you!"
            )
            whatsapp_url_kitchen = f"https://wa.me/{clean_kitchen_phone}?text={urllib.parse.quote(msg_kitchen)}"

            # Camp Coordinator (07065213082) Message
            msg_camp = (
                f"Hello TCGC Camp Coordinator,\n\n"
                f"My name is {reg.first_name} {reg.surname}.\n"
                f"I have registered for Image & Glory Conference 2026 (IMGC 2026) (TCGC Service Team / Day Attendee).\n\n"
                f"📋 Registration Code: *{reg.registration_code}*\n"
                f"🍽️ Meal Plan: *{plan_summary}*{fee_note}\n"
                f"📞 Phone: {reg.phone_number}\n\n"
                f"Please verify my registration and attendance details. Thank you!"
            )
            whatsapp_url_camp = f"https://wa.me/{clean_camp_phone}?text={urllib.parse.quote(msg_camp)}"

        whatsapp_url = whatsapp_url_camp
        whatsapp_url_alt = whatsapp_url_kitchen

    return render(request, 'registration_confirmation.html', {
        'active_page': 'events',
        'reg': reg,
        'feeding_config': feeding_config,
        'whatsapp_url': whatsapp_url,
        'whatsapp_url_alt': whatsapp_url_alt,
        'whatsapp_url_camp': whatsapp_url_camp,
        'whatsapp_url_kitchen': whatsapp_url_kitchen,
        'camp_coordinator_phone': CAMP_COORDINATOR_PHONE,
        'kitchen_coordinator_phone': KITCHEN_COORDINATOR_PHONE,
        'camp_phone_1': CAMP_COORDINATOR_PHONE,
        'camp_phone_2': KITCHEN_COORDINATOR_PHONE,
        'is_updated': request.GET.get('updated') == '1',
    })


def registration_edit_lookup(request):
    """
    Allows IMGC 2026 registrants to retrieve their registration by Phone Number or Email
    so they can edit and update their details.
    """
    error_message = None
    matches = None
    identifier = ''

    if request.method in ('POST', 'GET'):
        identifier = (request.POST.get('identifier') or request.GET.get('identifier') or '').strip()
        if identifier:
            clean_digits = ''.join(c for c in identifier if c.isdigit())

            # Match by email (case-insensitive) or exact registration code
            q_filter = Q(email__iexact=identifier) | Q(registration_code__iexact=identifier)
            if len(clean_digits) >= 10:
                last_10 = clean_digits[-10:]
                q_filter |= Q(phone_number__endswith=last_10)
            elif clean_digits:
                q_filter |= Q(phone_number__icontains=clean_digits)

            matches = ConferenceRegistration.objects.filter(q_filter).order_by('-created_at')

            if matches.exists():
                if matches.count() == 1:
                    reg = matches.first()
                    return redirect('registration_edit', registration_code=reg.registration_code)
                # If multiple matches, stay on page to let user pick which attendee to edit
            else:
                error_message = f"No IMGC 2026 registration was found matching '{identifier}'. Please check your phone number or email and try again, or register as a new attendee."

    return render(request, 'registration_lookup.html', {
        'active_page': 'events',
        'identifier': identifier,
        'error_message': error_message,
        'matches': matches,
    })


def registration_edit(request, registration_code):
    """
    Allows a registrant to edit and update their IMGC 2026 registration details.
    """
    reg = get_object_or_404(ConferenceRegistration, registration_code=registration_code)
    feeding_config = IMGCFeedingConfig.get_config()
    errors = {}

    if request.method == 'POST':
        surname = request.POST.get('surname', '').strip()
        first_name = request.POST.get('first_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        phone_country_code = request.POST.get('phone_country_code', '+234').strip() or '+234'
        raw_phone = request.POST.get('phone_number', '').strip()
        gender = request.POST.get('gender', '').strip().lower()
        age_range = request.POST.get('age_range', '').strip()
        designation = request.POST.get('designation', '').strip()
        other_designation = request.POST.get('other_designation', '').strip()
        city = request.POST.get('city', '').strip()
        state = request.POST.get('state', '').strip()
        country = request.POST.get('country', 'Nigeria').strip() or 'Nigeria'

        is_first_time_raw = (
            request.POST.get('is_first_time')
            or request.POST.get('first_time_attending')
            or 'no'
        ).strip().lower()
        is_first_time = is_first_time_raw in ['yes', 'true', '1']

        raw_mode = request.POST.get('attendance_mode', 'camping').strip()
        mode_map = {
            'onsite_camp': 'camping',
            'camping': 'camping',
            'physical_day': 'non_camping',
            'non_camping': 'non_camping',
            'virtual_streaming': 'online',
            'online': 'online',
        }
        attendance_mode = mode_map.get(raw_mode, raw_mode or 'camping')
        feeding_subscription = request.POST.get('feeding_subscription', 'none').strip()
        special_notes = (
            request.POST.get('special_notes')
            or request.POST.get('expectation')
            or ''
        ).strip()

        # Format phone number
        if raw_phone:
            if raw_phone.startswith('+'):
                phone_number = raw_phone
            elif raw_phone.startswith('0') and phone_country_code == '+234':
                phone_number = f"{phone_country_code}{raw_phone[1:]}"
            else:
                phone_number = f"{phone_country_code}{raw_phone}"
        else:
            phone_number = ''

        # Validation
        if not surname:
            errors['surname'] = 'Surname is required'
        if not first_name:
            errors['first_name'] = 'First name is required'
        if not email or '@' not in email:
            errors['email'] = 'A valid email address is required'
        if not raw_phone:
            errors['phone_number'] = 'Phone number is required'
        if not gender:
            errors['gender'] = 'Please select your gender'
        if not age_range:
            errors['age_range'] = 'Please select your age range'
        if not designation:
            errors['designation'] = 'Please select your designation'
        if not city:
            errors['city'] = 'City is required'
        if not country:
            errors['country'] = 'Country is required'
        if not attendance_mode:
            errors['attendance_mode'] = 'Please select your mode of attendance'

        # Check duplicate email & phone against OTHER registrations (exclude self)
        if not errors.get('email') and email:
            dup_email = ConferenceRegistration.objects.filter(email__iexact=email).exclude(pk=reg.pk).first()
            if dup_email:
                errors['email'] = f"Another attendee is already registered with this email ({dup_email.registration_code})."

        if not errors.get('phone_number') and phone_number:
            clean_digits = ''.join(c for c in phone_number if c.isdigit())
            if len(clean_digits) >= 10:
                last_10 = clean_digits[-10:]
                dup_phone = ConferenceRegistration.objects.filter(phone_number__endswith=last_10).exclude(pk=reg.pk).first()
            else:
                dup_phone = ConferenceRegistration.objects.filter(phone_number__iexact=phone_number).exclude(pk=reg.pk).first()
            if dup_phone:
                errors['phone_number'] = f"Another attendee is already registered with this phone number ({dup_phone.registration_code})."

        # Validate feeding subscription
        if attendance_mode == 'camping':
            if feeding_subscription not in ['lunch_dinner', 'lunch_only', 'none']:
                feeding_subscription = 'lunch_dinner'
        elif attendance_mode == 'non_camping':
            if feeding_subscription not in ['lunch_dinner', 'lunch_only', 'none']:
                feeding_subscription = 'none'
        else:
            feeding_subscription = 'none'

        feeding_days = request.POST.get('feeding_days', '').strip()
        if feeding_subscription == 'lunch_only':
            if not feeding_days or feeding_days.lower() in ('all', 'all days', 'all_days'):
                feeding_days = 'All Days'
        elif feeding_subscription == 'lunch_dinner':
            feeding_days = 'All Days'
        else:
            feeding_days = ''

        feeding_disabled = bool(getattr(feeding_config, 'disable_feeding', False))
        if feeding_disabled:
            # Prevent anyone from subscribing for feeding when disabled; preserve existing plan only if already subscribed
            if reg.feeding_subscription in ['lunch_dinner', 'lunch_only']:
                if feeding_subscription != 'none':
                    feeding_subscription = reg.feeding_subscription
                    feeding_days = reg.feeding_days or ('All Days' if feeding_subscription == 'lunch_dinner' else '')
            else:
                feeding_subscription = 'none'
                feeding_days = ''

        if errors:
            first_err_msg = next(iter(errors.values()), 'Please check your input and try again.')
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
                return JsonResponse({
                    'status': 'error',
                    'success': False,
                    'message': first_err_msg,
                    'errors': errors,
                }, status=400)
            return render(request, 'registration_edit.html', {
                'active_page': 'events',
                'registration': reg,
                'errors': errors,
                'form_data': request.POST,
                'camping_phone': CAMPING_DISPATCH_PHONE,
                'lunch_phone': LUNCH_DISPATCH_PHONE,
                'service_team_daily_cost': feeding_config.service_team_daily_cost,
                'feeding_disabled': feeding_disabled,
            })

        # Recalculate fees
        calculated_amount = Decimal('0.00')
        if attendance_mode == 'camping':
            calculated_amount = Decimal('13000.00')
        elif designation == 'church_worker' and feeding_subscription == 'lunch_only':
            if not feeding_days or feeding_days.strip().lower() in ('all', 'all days', 'all 5 days', 'all_days'):
                days_count = 5
            else:
                days_list = [d.strip() for d in feeding_days.split(',') if d.strip()]
                days_count = len(days_list) if days_list else 5
            calculated_amount = Decimal(days_count) * feeding_config.service_team_daily_cost

        requires_dispatch = False
        target_phone = None
        if attendance_mode == 'camping':
            requires_dispatch = True
            target_phone = CAMPING_DISPATCH_PHONE
        elif feeding_subscription in ['lunch_dinner', 'lunch_only']:
            requires_dispatch = True
            target_phone = CAMPING_DISPATCH_PHONE

        # Update record
        reg.surname = surname
        reg.first_name = first_name
        reg.email = email
        reg.phone_number = phone_number
        reg.gender = gender
        reg.age_range = age_range
        reg.designation = designation
        reg.other_designation = other_designation
        reg.city = city
        reg.state = state
        reg.country = country
        reg.is_first_time = is_first_time
        reg.attendance_mode = attendance_mode
        reg.feeding_subscription = feeding_subscription
        reg.feeding_days = feeding_days
        reg.amount_paid = calculated_amount
        reg.special_notes = special_notes
        reg.requires_code_dispatch = requires_dispatch
        reg.dispatch_phone_target = target_phone
        reg.save()

        # Forward update to backend if available
        backend_payload = {
            'registration_code': reg.registration_code,
            'surname': surname,
            'first_name': first_name,
            'email': email,
            'phone_country_code': phone_country_code,
            'phone_number': phone_number,
            'gender': gender,
            'age_range': age_range,
            'designation': designation,
            'other_designation': other_designation,
            'city': city,
            'state': state,
            'country': country,
            'is_first_time': 'yes' if is_first_time else 'no',
            'attendance_mode': attendance_mode,
            'feeding_subscription': feeding_subscription,
            'feeding_days': feeding_days,
            'special_notes': special_notes,
            'amount_paid': float(calculated_amount),
        }
        _forward_registration_to_backend(backend_payload)

        confirmation_url = reverse('registration_confirmation', kwargs={'registration_code': reg.registration_code}) + '?updated=1'

        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({
                'status': 'success',
                'success': True,
                'message': 'Registration updated successfully!',
                'redirect_url': confirmation_url,
            })

        return redirect(confirmation_url)

    # Initial GET request - populate form_data from existing registration
    raw_phone_display = reg.phone_number
    if raw_phone_display.startswith(reg.phone_country_code):
        raw_phone_display = raw_phone_display[len(reg.phone_country_code):]
    elif raw_phone_display.startswith('234') and reg.phone_country_code == '+234':
        raw_phone_display = raw_phone_display[3:]

    form_data = {
        'surname': reg.surname,
        'first_name': reg.first_name,
        'email': reg.email,
        'phone_country_code': reg.phone_country_code or '+234',
        'phone_number': raw_phone_display,
        'gender': reg.gender,
        'age_range': reg.age_range,
        'designation': reg.designation,
        'other_designation': reg.other_designation or '',
        'city': reg.city,
        'state': reg.state or '',
        'country': reg.country or 'Nigeria',
        'is_first_time': 'yes' if reg.is_first_time else 'no',
        'attendance_mode': reg.attendance_mode,
        'feeding_subscription': reg.feeding_subscription,
        'feeding_days': reg.feeding_days or '',
        'expectation': reg.special_notes or '',
        'special_notes': reg.special_notes or '',
    }

    return render(request, 'registration_edit.html', {
        'active_page': 'events',
        'registration': reg,
        'form_data': form_data,
        'errors': errors,
        'camping_phone': CAMPING_DISPATCH_PHONE,
        'lunch_phone': LUNCH_DISPATCH_PHONE,
        'service_team_daily_cost': feeding_config.service_team_daily_cost,
        'feeding_disabled': bool(getattr(feeding_config, 'disable_feeding', False)),
    })


def video_streaming(request):
    is_app = (
        request.GET.get('app') == '1'
        or request.GET.get('webview') == '1'
        or 'watchlive_mobile' in request.path
        or request.path.startswith('/app/')
    )
    youtube_live_info = get_youtube_live_info()
    template_name = 'video_streaming_mobile.html' if is_app else 'video_streaming.html'
    return render(request, template_name, {
        'active_page': 'media',
        'is_app': is_app,
        'youtube_live_info': youtube_live_info,
        'youtube_live_json': json.dumps(youtube_live_info),
    })


def _fetch_backend_radio_status(private_token=''):
    fallback = {
        'is_live': False,
        'title': 'Citygate Radio',
        'stream_url': '',
        'listener_count': 0,
        'reactions': {'amen': 0, 'blessed': 0, 'love': 0, 'praise': 0},
        'total_reactions': 0,
    }
    try:
        from urllib.parse import urlencode
        url = 'https://tcgc.thecitygatechurch.org/api/livestream/status/'
        if private_token:
            url += '?' + urlencode({'private_token': private_token})
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'TCGC-Web/1.0'},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if isinstance(data, dict):
                return data
    except Exception as e:
        logger.debug(f"[CitygateRadio] Backend status fetch error: {e}")
    return fallback


def citygate_radio(request):
    """Standalone Citygate Radio web studio page on thecitygatechurch.org."""
    private_key = (request.GET.get('key') or request.GET.get('private_token') or '').strip()
    live_status = _fetch_backend_radio_status(private_token=private_key)
    return render(request, 'citygate_radio.html', {
        'active_page': 'media',
        'live_status': live_status,
        'live_status_json': json.dumps(live_status),
        'private_key': private_key,
        'christmas_effect_enabled': _is_christmas_effect_enabled(),
    })


def api_radio_status(request):
    private_key = (request.GET.get('key') or request.GET.get('private_token') or '').strip()
    return JsonResponse(_fetch_backend_radio_status(private_token=private_key))


def api_radio_chat(request):
    try:
        from urllib.parse import urlencode
        private_key = (request.GET.get('key') or request.GET.get('private_token') or '').strip()
        url = 'https://tcgc.thecitygatechurch.org/api/livestream/chat/'
        if private_key:
            url += '?' + urlencode({'private_token': private_key})
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'TCGC-Web/1.0'},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return JsonResponse(data)
    except Exception as e:
        return JsonResponse({'success': False, 'messages': [], 'error': str(e)})


@csrf_exempt
def api_radio_react(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    try:
        from urllib.parse import urlencode
        private_key = (request.GET.get('key') or request.GET.get('private_token') or '').strip()
        url = 'https://tcgc.thecitygatechurch.org/api/livestream/react/'
        if private_key:
            url += '?' + urlencode({'private_token': private_key})
        req = urllib.request.Request(
            url,
            data=request.body,
            headers={
                'Content-Type': 'application/json',
                'User-Agent': 'TCGC-Web/1.0',
            },
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return JsonResponse(data, status=resp.status)
    except urllib.error.HTTPError as he:
        try:
            err = json.loads(he.read().decode('utf-8'))
        except Exception:
            err = {'error': str(he)}
        return JsonResponse(err, status=he.code)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=502)


@csrf_exempt
def api_radio_heartbeat(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    try:
        from urllib.parse import urlencode
        private_key = (request.GET.get('key') or request.GET.get('private_token') or '').strip()
        url = 'https://tcgc.thecitygatechurch.org/api/livestream/heartbeat/'
        if private_key:
            url += '?' + urlencode({'private_token': private_key})

        client_ip = (
            (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
            or request.META.get('HTTP_X_REAL_IP')
            or request.META.get('REMOTE_ADDR')
            or ''
        )
        headers = {
            'Content-Type': 'application/json',
            'User-Agent': 'TCGC-Web/1.0',
        }
        if client_ip:
            headers['X-Forwarded-For'] = client_ip
            headers['X-Real-IP'] = client_ip

        req = urllib.request.Request(
            url,
            data=request.body or b'{}',
            headers=headers,
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return JsonResponse(data, status=resp.status)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=502)


def audio_streaming(request):
    is_app = (
        request.GET.get('app') == '1'
        or request.GET.get('webview') == '1'
        or 'listenlive_mobile' in request.path
        or 'watchlive_mobile' in request.path
        or request.path.startswith('/app/')
    )
    mixlr_info = get_mixlr_live_info()
    yt_info = get_youtube_live_info()
    if not mixlr_info.get('thumbnail_url') or mixlr_info.get('thumbnail_url') == '/static/images/current_broadcast_thumb.jpg':
        sermon = _fetch_latest_sermon_info()
        if sermon and sermon.get('thumbnail_url'):
            mixlr_info['thumbnail_url'] = sermon['thumbnail_url']
        elif yt_info.get('thumbnail_url'):
            mixlr_info['thumbnail_url'] = yt_info['thumbnail_url']
        else:
            mixlr_info['thumbnail_url'] = '/static/images/current_broadcast_thumb.jpg'
    if not mixlr_info.get('title') or mixlr_info.get('title') == 'The CityGate Church Live Broadcast':
        sermon = _fetch_latest_sermon_info()
        if sermon and sermon.get('title'):
            mixlr_info['title'] = sermon['title']
        elif yt_info.get('video_title'):
            mixlr_info['title'] = yt_info['video_title']
    template_name = 'audio_streaming_mobile.html' if is_app else 'audio_streaming.html'
    return render(request, template_name, {
        'active_page': 'media',
        'is_app': is_app,
        'mixlr_info': mixlr_info,
        'mixlr_json': json.dumps(mixlr_info),
        'youtube_live_info': yt_info,
    })


def ministries(request):
    return render(request, 'ministries.html', {'active_page': 'about'})


def subscribe_newsletter(request):
    if request.method == 'POST':
        email = request.POST.get('email', '').strip()
        if email:
            NewsletterSubscriber.objects.get_or_create(email=email)
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({
                    'status': 'success',
                    'message': 'Thank you for subscribing to The CityGate Church updates!'
                })
            messages.success(request, 'Thank you for subscribing to The CityGate Church updates!')
        else:
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'status': 'error', 'message': 'Please enter a valid email address.'}, status=400)
    return redirect(request.META.get('HTTP_REFERER', 'home'))


# ============================================================================
# Image & Glory Conference 2026 (IMGC) - Personalized Invitation Generator
# ============================================================================

def _generate_fls_invite_image(name_text, high_res=False):
    """
    Renders the customized Image & Glory Conference '26 invitation card with the specified recipient name.
    Matches font, slant alignment (10.93 degrees), and brand burgundy color (#811A19).
    Auto-scales the font size for long names to fit perfectly within the designated name space.
    """
    import os
    from PIL import Image, ImageDraw, ImageFont
    from django.conf import settings

    fls_dir = os.path.join(settings.BASE_DIR, 'static', 'fls')
    template_name = 'imgc_template.jpg' if high_res else 'imgc_template_web.jpg'
    template_path = os.path.join(fls_dir, template_name)
    if not os.path.exists(template_path):
        template_path = os.path.join(settings.BASE_DIR, 'staticfiles', 'fls', template_name)
    if not os.path.exists(template_path):
        template_name = 'fls_template.jpg' if high_res else 'fls_template_web.jpg'
        template_path = os.path.join(fls_dir, template_name)

    font_path = os.path.join(fls_dir, 'ClashDisplay-Semibold.ttf')
    if not os.path.exists(font_path):
        font_path = os.path.join(settings.BASE_DIR, 'staticfiles', 'fls', 'ClashDisplay-Semibold.ttf')

    clean_name = (name_text or '').strip().upper()

    img = Image.open(template_path).convert('RGB')
    if not clean_name:
        return img
    w, h = img.size

    # Reference resolution is 767 x 1024
    scale = w / 767.0
    cx = int(round(385 * scale))
    cy = int(round(474 * scale))
    y_offset = int(round(-20 * scale))
    max_w = int(round(340 * scale))
    base_fontsize = max(int(round(24 * scale)), 12)
    angle = 10.93

    try:
        font = ImageFont.truetype(font_path, base_fontsize)
    except Exception:
        font = ImageFont.load_default()

    scratch = Image.new('RGB', (10, 10))
    sdraw = ImageDraw.Draw(scratch)
    bbox = sdraw.textbbox((0, 0), clean_name, font=font)
    text_w = bbox[2] - bbox[0]

    if text_w > max_w:
        shrink = max_w / float(text_w)
        fontsize = max(int(base_fontsize * shrink), int(round(12 * scale)))
        try:
            font = ImageFont.truetype(font_path, fontsize)
        except Exception:
            pass

    txt_layer = Image.new('RGBA', (w, h), (255, 255, 255, 0))
    tdraw = ImageDraw.Draw(txt_layer)
    tdraw.text((cx, cy + y_offset), clean_name, fill='#811A19', font=font, anchor='mm')

    rotated = txt_layer.rotate(angle, resample=Image.Resampling.BICUBIC, center=(cx, cy))
    img.paste(rotated, (0, 0), rotated)
    return img


def fls_invite_view(request):
    """
    Public web view for Image & Glory Conference '26 personalized invitation (/imgc/invite/).
    Allows attendees and guests to view their personalized card, download HD image or PDF,
    and generate custom invitations to share with friends and family via WhatsApp.
    """
    import urllib.parse
    from django.shortcuts import render

    raw_name = request.GET.get('name', '').strip()
    inviter = request.GET.get('from', '').strip()
    phone = request.GET.get('phone', '').strip()
    tab = request.GET.get('tab', 'card').strip().lower()

    display_name = raw_name.upper() if raw_name else ""
    encoded_name = urllib.parse.quote(raw_name) if raw_name else ""
    encoded_inviter = urllib.parse.quote(inviter) if inviter else ""
    encoded_phone = urllib.parse.quote(phone) if phone else ""

    host_url = request.build_absolute_uri('/')[:-1]
    image_url = f"{host_url}/imgc26/invite/image/?name={encoded_name}&v=20261013" if encoded_name else f"{host_url}/imgc26/invite/image/?v=20261013"
    pdf_url = f"{host_url}/imgc26/invite/pdf/?name={encoded_name}&v=20261013" if encoded_name else f"{host_url}/imgc26/invite/pdf/?v=20261013"

    if encoded_name:
        share_url = f"{host_url}/imgc26/invite/?name={encoded_name}"
        if inviter:
            share_url += f"&from={encoded_inviter}"
        if phone:
            share_url += f"&phone={encoded_phone}"
    else:
        share_url = f"{host_url}/imgc26/invite/"
        params = []
        if inviter:
            params.append(f"from={encoded_inviter}")
        if phone:
            params.append(f"phone={encoded_phone}")
        if params:
            share_url += f"?{'&'.join(params)}"

    salutation = f"Dear {display_name},\n\n" if display_name else "Hello!\n\n"

    # Pre-formatted WhatsApp invitation message
    if inviter:
        contact_suffix = f" ({phone})" if phone else ""
        wa_text = (
            f"{salutation}"
            f"You are warmly invited by *{inviter}*{contact_suffix} to *Image & Glory Conference '26* "
            f"(Theme: *A Call to Worship: Becoming God's House*) at The CityGate Church!\n\n"
            f"📅 Date: 23rd–29th November, 2026\n"
            f"📍 Venue: 120, UI/Ojoo Road, Ajibode Junction, Ibadan\n"
        )
        if phone:
            wa_text += f"📞 Enquiries / RSVP: {phone}\n"
        wa_text += (
            f"\nHere is your official personalized invitation card:\n"
            f"{share_url}\n\n"
            f"We look forward to fellowshipping with you. God bless you!"
        )
    else:
        wa_text = (
            f"{salutation}"
            f"You are cordially invited to *Image & Glory Conference '26* "
            f"(Theme: *A Call to Worship: Becoming God's House*) at The CityGate Church!\n\n"
            f"📅 Date: 23rd–29th November, 2026\n"
            f"📍 Venue: 120, UI/Ojoo Road, Ajibode Junction, Ibadan\n\n"
            f"Tap the link below to view and download your personalized invitation card:\n"
            f"{share_url}\n\n"
            f"God bless you!"
        )
    wa_share_url = f"https://wa.me/?text={urllib.parse.quote(wa_text)}"

    page_title = f"Invitation for {display_name} | Image & Glory Conference '26" if display_name else "Image & Glory Conference '26 | Official Invitation"

    context = {
        'name': raw_name,
        'display_name': display_name,
        'inviter': inviter,
        'phone': phone,
        'tab': tab,
        'image_url': image_url,
        'pdf_url': pdf_url,
        'share_url': share_url,
        'wa_share_url': wa_share_url,
        'page_title': page_title,
    }
    return render(request, 'fls_invite.html', context)


def fls_invite_image_api(request):
    """
    Returns the customized Image & Glory Conference invitation card as JPEG.
    Query parameters:
    - name: recipient name (blank/omitted renders clean card)
    - download: 1 or true to force file download as attachment (high resolution)
    """
    import io
    import re
    from django.http import HttpResponse

    name = request.GET.get('name', '').strip()
    download = request.GET.get('download', '').lower() in ('1', 'true', 'yes')

    img = _generate_fls_invite_image(name, high_res=download)
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=95 if download else 90)
    buf.seek(0)

    response = HttpResponse(buf.getvalue(), content_type='image/jpeg')
    if download:
        clean_slug = re.sub(r'[^A-Za-z0-9_]+', '_', name.strip() or 'Invitation').strip('_')
        filename = f"TCGC_Image_And_Glory_Conference_2026_Invitation_{clean_slug}.jpg"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
    else:
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate'

    return response


def fls_invite_pdf_api(request):
    """
    Returns the official customized Image & Glory Conference invitation card as PDF.
    Query parameter:
    - name: recipient name (blank/omitted renders clean card)
    """
    import io
    import re
    from django.http import HttpResponse

    name = request.GET.get('name', '').strip()

    im1 = _generate_fls_invite_image(name, high_res=True)

    buf = io.BytesIO()
    im1.save(buf, format='PDF', resolution=150.0)
    buf.seek(0)

    clean_slug = re.sub(r'[^A-Za-z0-9_]+', '_', name.strip() or 'Invitation').strip('_')
    filename = f"TCGC_Image_And_Glory_Conference_2026_Invitation_{clean_slug}.pdf"

    response = HttpResponse(buf.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# ============================================================================
# "I Will Be Attending IMGC '26" Video & Picture DP Maker
# ============================================================================

def attending_dp_view(request):
    """
    Renders the dedicated "I Will Be Attending IMGC '26" DP & Video Maker page.
    Distinct from the invite card, this allows attendees to record/upload a video
    or picture, frame it in the official conference template, and download their DP/Video.
    """
    name = request.GET.get('name', '').strip()
    context = {
        'page_title': "I Will Be Attending | Image & Glory Conference '26",
        'initial_name': name,
        'canonical_url': request.build_absolute_uri('/imgc/attending/'),
        'share_url': request.build_absolute_uri('/imgc/attending/'),
        'conference_theme': "The Rise of True Worshippers (Building God's House and place of rest)",
        'conference_dates': "23rd – 29th November, 2026",
        'venue': "The CityGate Church, Ibadan",
    }
    return render(request, 'attending_dp.html', context)


@csrf_exempt
def api_generate_attending_video(request):
    """
    Server-side converter and compositor:
    Ensures 100% WhatsApp, iOS, and Android compatibility by encoding into
    standard H.264 video (yuv420p) + AAC stereo audio + MP4 faststart atom.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'POST method required'}, status=405)

    video_file = request.FILES.get('video')
    if not video_file:
        return JsonResponse({'error': 'No video file uploaded'}, status=400)

    import os
    import re
    import tempfile
    import subprocess
    from django.conf import settings

    name = request.POST.get('name', '').strip().upper()
    is_composited = request.POST.get('is_composited', 'false').lower() in ('true', '1')

    # Save uploaded video to temp file
    with tempfile.NamedTemporaryFile(suffix='.mp4', delete=False) as temp_in:
        for chunk in video_file.chunks():
            temp_in.write(chunk)
        temp_in_path = temp_in.name

    # 1. Fast Path: If client already rendered composite, transcode directly to WhatsApp standard (H.264 + AAC + faststart)
    if is_composited:
        fast_out_path = tempfile.mktemp(suffix='.mp4')
        try:
            cmd = [
                'ffmpeg', '-y',
                '-i', temp_in_path,
                '-c:v', 'libx264',
                '-preset', 'ultrafast',
                '-crf', '23',
                '-pix_fmt', 'yuv420p',
                '-c:a', 'aac',
                '-b:a', '128k',
                '-ar', '44100',
                '-movflags', '+faststart',
                fast_out_path
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
            if res.returncode == 0 and os.path.exists(fast_out_path) and os.path.getsize(fast_out_path) > 1000:
                with open(fast_out_path, 'rb') as f:
                    video_bytes = f.read()
                os.remove(fast_out_path)
                os.remove(temp_in_path)

                clean_name = re.sub(r'[^A-Za-z0-9_]+', '_', name or 'Attendee').strip('_')
                response = HttpResponse(video_bytes, content_type='video/mp4')
                response['Content-Disposition'] = f'attachment; filename="TCGC_IMGC26_Attending_Video_{clean_name}.mp4"'
                return response
        except Exception as e:
            logger.warning(f"[ATTENDING_VIDEO_FAST_CONVERT_FAIL] {e}")
            if os.path.exists(fast_out_path):
                os.remove(fast_out_path)

    # 2. Fallback Path: Raw user video composition using OpenCV and PIL
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    try:
        scale_val = float(request.POST.get('scale', 1.0))
    except Exception:
        scale_val = 1.0
    try:
        pan_x = int(float(request.POST.get('pan_x', 0)))
    except Exception:
        pan_x = 0
    try:
        pan_y = int(float(request.POST.get('pan_y', 0)))
    except Exception:
        pan_y = 0
    mirror = request.POST.get('mirror', 'false').lower() in ('true', '1')

    temp_out_path = tempfile.mktemp(suffix='.mp4')

    try:
        overlay_path = os.path.join(settings.BASE_DIR, 'static', 'fls', 'attending_overlay.png')
        overlay = cv2.imread(overlay_path, cv2.IMREAD_UNCHANGED)
        h_out, w_out, _ = overlay.shape

        win_cx, win_cy = 543.0, 523.35
        win_w, win_h = 507, 634
        angle_deg = 4.288
        alpha = overlay[:, :, 3] / 255.0
        fg = overlay[:, :, :3]

        cap = cv2.VideoCapture(temp_in_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        writer = cv2.VideoWriter(temp_out_path, fourcc, fps, (w_out, h_out))

        font_path = os.path.join(settings.BASE_DIR, 'static', 'fls', 'ClashDisplay-Semibold.ttf')
        try:
            font = ImageFont.truetype(font_path, 24)
        except Exception:
            font = ImageFont.load_default()

        frame_count = 0
        max_frames = int(fps * 15) # limit to 15 seconds max

        while cap.isOpened() and frame_count < max_frames:
            ret, frame = cap.read()
            if not ret:
                break
            frame_count += 1

            if mirror:
                frame = cv2.flip(frame, 1)

            uf_h, uf_w, _ = frame.shape
            base_scale = max(win_w / uf_w, win_h / uf_h)
            final_scale = base_scale * scale_val
            nw, nh = int(uf_w * final_scale), int(uf_h * final_scale)
            scaled = cv2.resize(frame, (nw, nh))

            cx = (nw - win_w) // 2 - pan_x
            cy = (nh - win_h) // 2 - pan_y
            cx = max(0, min(cx, nw - win_w))
            cy = max(0, min(cy, nh - win_h))
            cropped = scaled[cy:cy+win_h, cx:cx+win_w]

            M_rot = cv2.getRotationMatrix2D((win_w / 2, win_h / 2), -angle_deg, 1.0)
            M_rot[0, 2] += (win_cx - win_w / 2)
            M_rot[1, 2] += (win_cy - win_h / 2)
            canvas_frame = cv2.warpAffine(cropped, M_rot, (w_out, h_out), flags=cv2.INTER_LINEAR)

            composite = (fg * alpha[:, :, np.newaxis] + canvas_frame * (1.0 - alpha[:, :, np.newaxis])).astype(np.uint8)

            if name:
                pil_img = Image.fromarray(cv2.cvtColor(composite, cv2.COLOR_BGR2RGB))
                txt_layer = Image.new('RGBA', (600, 100), (0, 0, 0, 0))
                draw_txt = ImageDraw.Draw(txt_layer)
                draw_txt.text((300, 50), name, font=font, fill=(160, 21, 36), anchor='mm')
                rot_txt = txt_layer.rotate(-angle_deg, resample=Image.BICUBIC, expand=True)
                rw, rh = rot_txt.size
                pil_img.paste(rot_txt, (int(538 - rw / 2), int(896 - rh / 2)), rot_txt)
                composite = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)

            writer.write(composite)

        cap.release()
        writer.release()

        # Multiplex audio and convert to WhatsApp-standard H.264 + AAC + faststart MP4
        final_video_path = temp_out_path
        audio_out_path = tempfile.mktemp(suffix='.mp4')
        try:
            cmd = [
                'ffmpeg', '-y',
                '-i', temp_out_path,
                '-i', temp_in_path,
                '-c:v', 'libx264',
                '-preset', 'ultrafast',
                '-crf', '23',
                '-pix_fmt', 'yuv420p',
                '-c:a', 'aac',
                '-b:a', '128k',
                '-ar', '44100',
                '-map', '0:v:0',
                '-map', '1:a:0?',
                '-shortest',
                '-movflags', '+faststart',
                audio_out_path
            ]
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=35)
            if res.returncode == 0 and os.path.exists(audio_out_path) and os.path.getsize(audio_out_path) > 1000:
                final_video_path = audio_out_path
        except Exception as e:
            logger.warning(f"[ATTENDING_VIDEO_FFMPEG_FAIL] {e}")
            final_video_path = temp_out_path

        with open(final_video_path, 'rb') as f:
            video_bytes = f.read()

        if os.path.exists(audio_out_path):
            os.remove(audio_out_path)

        clean_name = re.sub(r'[^A-Za-z0-9_]+', '_', name or 'Attendee').strip('_')
        response = HttpResponse(video_bytes, content_type='video/mp4')
        response['Content-Disposition'] = f'attachment; filename="TCGC_IMGC26_Attending_Video_{clean_name}.mp4"'
        return response

    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)
    finally:
        if os.path.exists(temp_in_path):
            os.remove(temp_in_path)
        if os.path.exists(temp_out_path):
            os.remove(temp_out_path)


# ============================================================================
# PRAISE REPORTS & TESTIMONIES VIEW
# ============================================================================

def testimony_view(request):
    """
    Public Praise Reports & Testimonies Page.
    Allows church members and visitors to share what God has done.
    Saves directly to database and synchronizes with TCGC_BACKEND dashboard.
    """
    import requests

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        phone_number = request.POST.get('phone_number', '').strip()
        city = request.POST.get('city', '').strip()
        state = request.POST.get('state', '').strip()
        country = request.POST.get('country', 'Nigeria').strip() or 'Nigeria'
        category = request.POST.get('category', 'general').strip()
        title = request.POST.get('title', '').strip()
        content = request.POST.get('content', '').strip()
        share_preference = request.POST.get('share_preference', 'public').strip()

        errors = {}
        if not full_name:
            errors['full_name'] = 'Please enter your full name.'
        if not title:
            errors['title'] = 'Please provide a title or headline for your testimony.'
        if not content:
            errors['content'] = 'Please write your testimony story.'
        elif len(content) < 15:
            errors['content'] = 'Please provide a more detailed testimony story (at least 15 characters).'

        if errors:
            first_err = next(iter(errors.values()))
            if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
                return JsonResponse({'status': 'error', 'success': False, 'errors': errors, 'message': first_err}, status=400)
            return render(request, 'testimony.html', {
                'active_page': 'testimony',
                'errors': errors,
                'form_data': request.POST,
                'category_choices': Testimony.CATEGORY_CHOICES,
                'share_choices': Testimony.SHARE_CHOICES,
            })

        # Client IP
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip_address = x_forwarded_for.split(',')[0].strip()
        else:
            ip_address = request.META.get('REMOTE_ADDR')

        # Forward to TCGC_BACKEND API
        backend_payload = {
            'full_name': full_name,
            'email': email,
            'phone_number': phone_number,
            'city': city,
            'state': state,
            'country': country,
            'category': category,
            'title': title,
            'content': content,
            'share_preference': share_preference,
        }
        endpoints = [
            'http://127.0.0.1:8000/api/v1/testimony/submit/',
            'https://tcgc.thecitygatechurch.org/api/v1/testimony/submit/',
        ]
        backend_synced = False
        for url in endpoints:
            try:
                r = requests.post(url, json=backend_payload, headers={'Content-Type': 'application/json'}, timeout=4)
                if r.status_code in [200, 201]:
                    backend_synced = True
                    break
            except Exception as e:
                logger.debug(f"[TESTIMONY_FORWARD_FAIL] {url}: {e}")
                continue

        # If not synced via backend endpoint, save directly via model
        if not backend_synced:
            try:
                Testimony.objects.create(
                    full_name=full_name,
                    email=email or None,
                    phone_number=phone_number or None,
                    city=city or None,
                    state=state or None,
                    country=country,
                    category=category,
                    title=title,
                    content=content,
                    share_preference=share_preference,
                    status='pending',
                    ip_address=ip_address,
                )
            except Exception as e:
                logger.error(f"[TESTIMONY_LOCAL_SAVE_ERROR] {e}")

        success_msg = "Glory to God! Your testimony has been received with great joy and will be reviewed by the pastoral leadership."

        if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.content_type == 'application/json':
            return JsonResponse({
                'status': 'success',
                'success': True,
                'message': success_msg,
            })

        messages.success(request, success_msg)
        return render(request, 'testimony.html', {
            'active_page': 'testimony',
            'submitted': True,
            'success_message': success_msg,
            'category_choices': Testimony.CATEGORY_CHOICES,
            'share_choices': Testimony.SHARE_CHOICES,
        })

    # GET request
    featured_testimonies = []
    try:
        featured_testimonies = Testimony.objects.filter(status='approved').order_by('-is_featured', '-created_at')[:6]
    except Exception:
        featured_testimonies = []

    return render(request, 'testimony.html', {
        'active_page': 'testimony',
        'form_data': {},
        'errors': {},
        'featured_testimonies': featured_testimonies,
        'category_choices': Testimony.CATEGORY_CHOICES,
        'share_choices': Testimony.SHARE_CHOICES,
    })
