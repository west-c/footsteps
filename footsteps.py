import datetime
import json
import os
import time
from zoneinfo import ZoneInfo

import requests
import boto3


# Google Health API
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GOOGLE_STEPS_URL = (
    'https://health.googleapis.com/v4/users/me/'
    'dataTypes/steps/dataPoints:dailyRollUp'
)

GOOGLE_CLIENT_ID = os.environ['GOOGLE_CLIENT_ID']
GOOGLE_CLIENT_SECRET = os.environ['GOOGLE_CLIENT_SECRET']

# AWS S3 Setting
# ローカル検証時は未設定でも動作する
S3_BUCKET_NAME = os.environ.get('S3_BUKET_NAME')
TOKEN_OBJECT_KEY_NAME = os.environ.get('TOKEN_OBJECT_KEY_NAME')

# Pixela Setting
PIXELA_USER_TOKEN = os.environ.get('PIXELA_USER_TOKEN')
PIXELA_URL = os.environ.get('PIXELA_URL')
PIXELA_503_RETRY_COUNT = 10

# Local Setting
LOCAL_TOKEN_FILE_NAME = 'google_token.json'
DRY_RUN = os.environ.get('DRY_RUN', 'false').lower() == 'true'

JST = ZoneInfo('Asia/Tokyo')


def main():
    today = datetime.datetime.now(JST).date()
    yesterday = today - datetime.timedelta(days=1)

    target_date_input = os.environ.get('TARGET_DATE', '').strip()

    if target_date_input:
        try:
            target_date = datetime.datetime.strptime(
                target_date_input, '%Y-%m-%d'
            ).date()
        except ValueError as exc:
            raise ValueError(
                'TARGET_DATE must be a valid date in YYYY-MM-DD format.'
            ) from exc

        if target_date.isoformat() != target_date_input:
            raise ValueError(
                'TARGET_DATE must be a valid date in YYYY-MM-DD format.'
            )
    else:
        target_date = yesterday

    next_date = target_date + datetime.timedelta(days=1)

    token = load_google_token()
    token = refresh_google_token(token)

    steps = get_steps(target_date, next_date, token['access_token'])

    print(f'{target_date}: {steps} steps')

    if DRY_RUN:
        print('DRY_RUN is enabled. Skip Pixela registration.')
    else:
        plot_pixela(target_date, steps)


def load_google_token():
    """
    ローカルファイルが存在する場合はそちらを使用する。
    存在しない場合はAWS S3から読み込む。
    """
    if os.path.exists(LOCAL_TOKEN_FILE_NAME):
        with open(LOCAL_TOKEN_FILE_NAME, encoding='utf-8') as f:
            return json.load(f)

    if not S3_BUCKET_NAME or not TOKEN_OBJECT_KEY_NAME:
        raise Exception(
            'Token file was not found. '
            'Prepare google_token.json or configure AWS S3.'
        )

    s3 = boto3.client('s3')
    response = s3.get_object(
        Bucket=S3_BUCKET_NAME,
        Key=TOKEN_OBJECT_KEY_NAME
    )

    return json.loads(response['Body'].read().decode('utf-8'))


def save_google_token(token: dict):
    """
    ローカルファイルに保存する。
    S3の設定がある場合は、S3にも保存する。
    """
    with open(LOCAL_TOKEN_FILE_NAME, 'w', encoding='utf-8') as f:
        json.dump(token, f, ensure_ascii=False, indent=4)

    if S3_BUCKET_NAME and TOKEN_OBJECT_KEY_NAME:
        s3 = boto3.client('s3')
        s3.put_object(
            Bucket=S3_BUCKET_NAME,
            Key=TOKEN_OBJECT_KEY_NAME,
            Body=json.dumps(token).encode('utf-8'),
            ContentType='application/json'
        )


def refresh_google_token(token: dict):
    """
    リフレッシュトークンを使ってアクセストークンを更新する。
    """
    response = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            'client_id': GOOGLE_CLIENT_ID,
            'client_secret': GOOGLE_CLIENT_SECRET,
            'refresh_token': token['refresh_token'],
            'grant_type': 'refresh_token'
        },
        timeout=30
    )

    if response.status_code != 200:
        raise Exception(
            f'Google token refresh failed: '
            f'{response.status_code} {response.text}'
        )

    new_token = response.json()

    # refresh_tokenがレスポンスに含まれない場合は既存のものを維持する
    if 'refresh_token' not in new_token:
        new_token['refresh_token'] = token['refresh_token']

    save_google_token(new_token)

    return new_token


def get_steps(from_date: datetime.date,
              to_date: datetime.date,
              access_token: str):
    """
    Google Health APIから指定日の歩数を取得する。

    from_date: 取得開始日（含む）
    to_date: 取得終了日（含まない）
    """
    body = {
        'range': {
            'start': {
                'date': {
                    'year': from_date.year,
                    'month': from_date.month,
                    'day': from_date.day
                },
                'time': {
                    'hours': 0,
                    'minutes': 0,
                    'seconds': 0,
                    'nanos': 0
                }
            },
            'end': {
                'date': {
                    'year': to_date.year,
                    'month': to_date.month,
                    'day': to_date.day
                },
                'time': {
                    'hours': 0,
                    'minutes': 0,
                    'seconds': 0,
                    'nanos': 0
                }
            }
        },
        'windowSizeDays': 1
    }

    response = requests.post(
        GOOGLE_STEPS_URL,
        headers={
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json'
        },
        json=body,
        timeout=30
    )

    if response.status_code != 200:
        raise Exception(
            f'Google Health API request failed: '
            f'{response.status_code} {response.text}'
        )

    response_body = response.json()
    data_points = response_body.get('rollupDataPoints', [])

    if not data_points:
        print(f'No step data found for {from_date}.')
        return 0

    return int(data_points[0]['steps']['countSum'])


def plot_pixela(date: datetime.date, steps: int):
    date_str = date.strftime('%Y%m%d')

    headers = {
        'X-USER-TOKEN': PIXELA_USER_TOKEN
    }

    body = {
        'date': date_str,
        'quantity': str(steps)
    }

    retries = 0

    while True:
        response = requests.post(
            PIXELA_URL,
            headers=headers,
            json=body,
            timeout=30
        )

        if response.status_code == 200:
            print(f'{date}: {steps} steps is plotted.')
            break

        elif response.status_code == 503:
            if retries < PIXELA_503_RETRY_COUNT:
                retries += 1
                print(f'503 encountered: retries = {retries}')
                time.sleep(1)
            else:
                raise Exception(
                    f'{date}: {steps} retry count exceeded.'
                )

        else:
            raise Exception(
                f'{date}: {response.status_code} occurred. '
                f'{response.text}'
            )


if __name__ == '__main__':
    main()