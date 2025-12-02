import asyncio
import json
import operator
import os
import platform
import random
import sys
from datetime import datetime, timedelta
from tkinter import *

import requests
from selenium.common.exceptions import ElementNotInteractableException, NoSuchElementException
from selenium.webdriver.common.by import By
import undetected_chromedriver as uc

ops = {
    '>': operator.gt,
    '<': operator.lt,
}

URL = 'https://pocket2.click/cabinet/demo-quick-high-low'
PERIOD = 1
ASSETS = {}
CANDLES = {}
ACTIONS = {}
TRADES = 0
TRADING_ALLOWED = True
CURRENT_ASSET = None
SETTINGS = {}
MARTINGALE_LIST = []
MARTINGALE_LAST_ACTION_ENDS_AT = datetime.now()
MARTINGALE_AMOUNT_SET = False
MARTINGALE_INITIAL = True
NUMBERS = {str(i): str(i) for i in range(10)}
INITIAL_DEPOSIT = None
SETTINGS_PATH = 'settings.txt'

def log(*args):
    print(datetime.now().strftime('%Y-%m-%d %H:%M:%S'), *args)

async def get_driver():
    options = uc.ChromeOptions()
    options.set_capability('goog:loggingPrefs', {'performance': 'ALL'})
    options.add_argument('--ignore-ssl-errors')
    options.add_argument('--ignore-certificate-errors')
    options.add_argument('--disable-build-check')
    username = os.environ.get('USER', os.environ.get('USERNAME'))
    os_platform = platform.platform().lower()
    if 'windows' in os_platform:
        path_default = fr'C:\Users\{username}\AppData\Local\Google\Chrome\User Data\TradingBotProfile'
    else:
        path_default = ''
    options.add_argument(fr'--user-data-dir={path_default}')
    driver = uc.Chrome(options=options)
    return driver

async def websocket_log(driver):
    global ASSETS, PERIOD, CANDLES, ACTIONS, TRADES, CURRENT_ASSET
    for wsData in driver.get_log('performance'):
        message = json.loads(wsData['message'])['message']
        response = message.get('params', {}).get('response', {})
        if response.get('opcode', 0) == 2:
            payload_str = response['payloadData']
            # Validar que payload_str no esté vacío y sea un JSON válido
            if not payload_str or not payload_str.strip().startswith('{'):
                continue
            try:
                data = json.loads(payload_str)
            except Exception as e:
                log(f"Error decoding payload_str: {e}")
                continue
            if 'history' in data:
                if not CURRENT_ASSET:
                    CURRENT_ASSET = data['asset']
                if PERIOD != data['period']:
                    PERIOD = data['period']
                    CANDLES = {}
                    ACTIONS = {}
                candles = list(reversed(data['candles']))
                for tstamp, value in data['history']:
                    tstamp = int(float(tstamp))
                    candle = [tstamp, value, value, value, value]
                    candle[2] = value
                    if value > candle[3]:
                        candle[3] = value
                    if value < candle[4]:
                        candle[4] = value
                    if tstamp % PERIOD == 0:
                        if tstamp not in [c[0] for c in candles]:
                            candles.append([tstamp, value, value, value, value])
                CANDLES[data['asset']] = candles

async def switch_to_asset(driver, asset):
    global CURRENT_ASSET
    asset_favorites_items = driver.find_elements(By.CLASS_NAME, 'assets-favorites-item')
    for item in asset_favorites_items:
        if item.get_attribute('data-id') != asset:
            continue
        while True:
            await asyncio.sleep(0.1)
            if 'assets-favorites-item--active' in item.get_attribute('class'):
                CURRENT_ASSET = asset
                return True
            try:
                item.click()
            except:
                log(f'Asset {asset} is out of reach.')
                return False
    if asset == CURRENT_ASSET:
        return True

async def check_payout(driver, asset):
    payout = driver.find_element(By.CLASS_NAME, 'value__val-start').text
    if int(payout[1:-1]) >= SETTINGS['MIN_PAYOUT']:
        return True
    log(f'Payout {payout[1:]} is not allowed for asset {asset}')
    ACTIONS[asset] = datetime.now() + timedelta(minutes=1)
    return False

async def create_order(driver, action, asset, sstrategy=None):
    global ACTIONS
    if ACTIONS.get(asset) and ACTIONS[asset] + timedelta(seconds=PERIOD * 2) > datetime.now():
        return False
    try:
        switch = await switch_to_asset(driver, asset)
        if not switch:
            return False
        ok_payout = await check_payout(driver, asset)
        if not ok_payout:
            return False
        vice_versa = sstrategy['vice_versa'] if sstrategy else SETTINGS.get('VICE_VERSA', False)
        if vice_versa:
            action = 'call' if action == 'put' else 'put'
        driver.find_element(by=By.CLASS_NAME, value=f'btn-{action}').click()
        ACTIONS[asset] = datetime.now()
        log(f'{action.capitalize()} on asset: {asset}')
    except Exception as e:
        log("Can't create order", e)
        return False
    return True

async def calculate_last_wma(candles, period):
    if len(candles) < period:
        raise ValueError('Not enough data points to calculate WMA.')
    weights = list(range(1, period + 1))
    weighted_prices = [candles[i] * weights[i] for i in range(-period, 0)]
    return sum(weighted_prices) / sum(weights)

async def calculate_last_ema(candles, period, multiplier):
    if len(candles) < period:
        raise ValueError("Not enough data points to calculate EMA.")
    sma = sum(candles[:period]) / period
    ema = sma
    for price in candles[period:]:
        ema = (price - ema) * multiplier + ema
    return ema

async def moving_averages_cross(candles, sstrategy=None):
    fast_ma = sstrategy['fast_ma'] if sstrategy else SETTINGS['FAST_MA']
    fast_ma_type = sstrategy['fast_ma_type'] if sstrategy else SETTINGS.get('FAST_MA_TYPE', 'SMA')
    slow_ma = sstrategy['slow_ma'] if sstrategy else SETTINGS['SLOW_MA']
    slow_ma_type = sstrategy['slow_ma_type'] if sstrategy else SETTINGS.get('SLOW_MA_TYPE', 'SMA')
    candles = [c[2] for c in candles]
    if fast_ma >= slow_ma:
        log("Moving averages 'fast' can't be bigger than 'slow'")
        return None
    if fast_ma_type == 'EMA':
        multiplier = 2 / (fast_ma + 1)
        fast_ma_previous = await calculate_last_ema(candles[-fast_ma-10:-1], fast_ma, multiplier)
        fast_ma_current = (candles[-1] - fast_ma_previous) * multiplier + fast_ma_previous
    elif fast_ma_type == 'WMA':
        fast_ma_previous = await calculate_last_wma(candles[-fast_ma-10:-1], fast_ma)
        fast_ma_current = await calculate_last_wma(candles[-fast_ma-9:], fast_ma)
    else:
        fast_ma_previous = sum([c for c in candles[-fast_ma-1:-1]]) / fast_ma
        fast_ma_current = sum([c for c in candles[-fast_ma:]]) / fast_ma
    if slow_ma_type == 'EMA':
        multiplier = 2 / (slow_ma + 1)
        slow_ma_previous = await calculate_last_ema(candles[-slow_ma-10:-1], slow_ma, multiplier)
        slow_ma_current = (candles[-1] - slow_ma_previous) * multiplier + slow_ma_previous
    elif slow_ma_type == 'WMA':
        slow_ma_previous = await calculate_last_wma(candles[-slow_ma-10:-1], slow_ma)
        slow_ma_current = await calculate_last_wma(candles[-slow_ma-9:], slow_ma)
    else:
        slow_ma_previous = sum([c for c in candles[-slow_ma-1:-1]]) / slow_ma
        slow_ma_current = sum([c for c in candles[-slow_ma:]]) / slow_ma
    try:
        if fast_ma_previous < slow_ma_previous and fast_ma_current > slow_ma_current:
            return 'call'
        elif fast_ma_previous > slow_ma_previous and fast_ma_current < slow_ma_current:
            return 'put'
    except Exception as e:
        log(e)
    return None

async def get_rsi(candles, sstrategy=None):
    period = sstrategy['rsi_period'] if sstrategy else SETTINGS['RSI_PERIOD']
    candles = [c[2] for c in candles]
    if len(candles) < period + 1:
        raise ValueError("Not enough data to calculate RSI.")
    gains = []
    losses = []
    for i in range(1, period + 1):
        delta = candles[i] - candles[i - 1]
        if delta > 0:
            gains.append(delta)
        else:
            losses.append(abs(delta))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    rsi_values = [None] * period
    if avg_loss == 0:
        rsi_values.append(100)
    else:
        rs = avg_gain / avg_loss
        rsi_values.append(100 - (100 / (1 + rs)))
    for i in range(period + 1, len(candles)):
        delta = candles[i] - candles[i - 1]
        gain = max(delta, 0)
        loss = abs(min(delta, 0))
        avg_gain = ((avg_gain * (period - 1)) + gain) / period
        avg_loss = ((avg_loss * (period - 1)) + loss) / period
        if avg_loss == 0:
            rsi = 100
        else:
            rs = avg_gain / avg_loss
            rsi = 100 - (100 / (1 + rs))
        rsi_values.append(rsi)
    return rsi_values

def get_rsi_lower(rsi_upper):
    return 100 - rsi_upper

def get_rsi_put_sign(call_sign):
    return '<' if call_sign == '>' else '>'

async def rsi_strategy(candles, action, sstrategy=None):
    rsi = await get_rsi(candles)
    rsi_upper = sstrategy['rsi_upper'] if sstrategy else SETTINGS.get('RSI_UPPER')
    rsi_lower = get_rsi_lower(rsi_upper)
    call_sign = sstrategy['rsi_call_sign'] if sstrategy else SETTINGS.get('RSI_CALL_SIGN')
    put_sign = get_rsi_put_sign(call_sign)
    if action == 'call' and ops[call_sign](rsi[-1], rsi_upper):
        return 'call'
    elif action == 'put' and ops[put_sign](rsi[-1], rsi_lower):
        return 'put'
    return None

async def check_strategies(candles, sstrategy=None):
    action = await moving_averages_cross(candles, sstrategy=sstrategy)
    if not action:
        return
    rsi_enabled = True if sstrategy else SETTINGS.get('RSI_ENABLED')
    if rsi_enabled:
        action = await rsi_strategy(candles, action, sstrategy=sstrategy)
        if not action:
            return
    return action

async def check_indicators(driver):
    global MARTINGALE_LAST_ACTION_ENDS_AT, MARTINGALE_AMOUNT_SET, MARTINGALE_INITIAL
    MARTINGALE_LIST = SETTINGS.get('MARTINGALE_LIST')
    base = '#modal-root > div > div > div > div > div.trading-panel-modal__in > div.virtual-keyboard > div > div:nth-child(%s) > div'
    action = None
    sstrategy = None
    for asset, candles in CANDLES.items():
        action = await check_strategies(candles, sstrategy=None)
        if not action:
            continue
        order_created = await create_order(driver, action, asset, sstrategy=sstrategy)
        if order_created:
            await asyncio.sleep(1)
            return

async def check_deposit(driver):
    global INITIAL_DEPOSIT, TRADING_ALLOWED
    try:
        deposit = driver.find_element(By.CSS_SELECTOR, value='body > div.wrapper > div.wrapper__top > header > div.right-block.js-right-block > div.right-block__item.js-drop-down-modal-open > div > div.balance-info-block__data > div.balance-info-block__balance > span')
        deposit = float(deposit.text.replace(',', ''))
    except Exception as e:
        print(e)
        return
    if INITIAL_DEPOSIT is None:
        INITIAL_DEPOSIT = deposit
        log(f'Initial deposit: {INITIAL_DEPOSIT}')
        await asyncio.sleep(1)
        return
    if SETTINGS.get('TAKE_PROFIT_ENABLED'):
        if deposit > INITIAL_DEPOSIT + SETTINGS.get('TAKE_PROFIT', 100):
            log(f'Take profit reached, trading stopped. Initial deposit: {INITIAL_DEPOSIT}, current deposit: {deposit}')
            TRADING_ALLOWED = False
    if SETTINGS.get('STOP_LOSS_ENABLED'):
        if deposit < INITIAL_DEPOSIT - SETTINGS.get('STOP_LOSS', 50):
            log(f'Stop loss reached, trading stopped. Initial deposit: {INITIAL_DEPOSIT}, current deposit: {deposit}')
            TRADING_ALLOWED = False

def cleanup_martingale_list(value):
    value = value.replace(' ', '')
    value_list = value.split(',')
    value_list = [int(v) for v in value_list]
    if len(value_list) < 2 or value_list[0] < 1 or value_list[0] > 19999 or value_list[-1] > 20000:
        raise
    martingale_list = []
    for i, v in enumerate(value_list):
        if i == 0:
            martingale_list.append(v)
        elif i < len(value_list):
            if value_list[i-1] < value_list[i]:
                martingale_list.append(v)
            else:
                raise
    return martingale_list

def read_settings():
    global SETTINGS
    try:
        with open(SETTINGS_PATH, 'r') as settings_file:
            for line in settings_file.readlines():
                parts = line.replace('\n', '').split(':')
                setting = parts[0]
                setting_type = parts[1]
                split = setting.split('=')
                value = split[1]
                if setting_type == 'bool':
                    value = True if value == 'True' else False
                elif setting_type == 'int':
                    value = int(value)
                elif setting_type == 'str':
                    if split[0] == 'MARTINGALE_LIST':
                        value = cleanup_martingale_list(value)
                    else:
                        value = value
                SETTINGS[split[0]] = value
    except FileNotFoundError as e:
        log(f'Settings.txt not found, creating it. Error: {e}')

def save_settings(**kwargs):
    global SETTINGS
    with open(SETTINGS_PATH, 'w') as settings_file:
        for setting, value in kwargs.items():
            if setting == 'MARTINGALE_LIST':
                SETTINGS[setting] = cleanup_martingale_list(value)
            else:
                SETTINGS[setting] = value
            settings_file.write(f"{setting}={value}:{type(value).__name__}\n")

def tkinter_run():
    global window
    window = Tk()
    window.geometry('550x250')
    window.title('Pocket Option Trading Bot Unlimited')
    read_settings()

    def enable_rsi():
        for el in [ent_rsi_period, lbl_rsi_period, lbl_rsi_call, lbl_rsi_put, rsi_upper_drop, ent_rsi_upper]:
            el.config(state='normal' if chk_rsi_var.get() else 'disabled')

    def enable_take_profit():
        ent_take_profit.config(state='normal' if chk_take_prof.get() else 'disabled')

    def enable_stop_loss():
        ent_stop_loss.config(state='normal' if chk_stop_lo.get() else 'disabled')

    def set_rsi_lower_sign(*args):
        rsi_lower_sign.set('<' if rsi_upper_sign.get() == '>' else '>')

    def set_rsi_lower(*args):
        try:
            value = rsi_upper_val.get()
            if value > 99:
                raise
            rsi_lower_val.set(100 - int(value))
        except:
            pass

    radio_var = IntVar()
    radio_var.set(1)
    Label(window, text='Strategies').grid(column=0, row=0)
    Radiobutton(window, text='Moving Averages Crossing', variable=radio_var, value=1, justify='left', anchor='w').grid(
        column=0, row=3, sticky=W)

    lbl_fast_ma = Label(window, text='Fast', justify='left')
    lbl_fast_ma.grid(column=0, row=4, sticky=W)
    fast_ma_type = StringVar(window)
    fast_ma_type.set(SETTINGS.get('FAST_MA_TYPE', 'SMA'))
    fast_ma_drop = OptionMenu(window, fast_ma_type, 'SMA', 'EMA', 'WMA')
    fast_ma_drop.grid(column=0, row=4)
    fast_ma_val = IntVar(value=SETTINGS.get('FAST_MA', 3))
    ent_fast_ma = Entry(window, width=2, justify='right', textvariable=fast_ma_val)
    ent_fast_ma.grid(column=0, row=4, sticky=E)

    lbl_slow_ma = Label(window, text='Slow', justify='left')
    lbl_slow_ma.grid(column=0, row=5, sticky=W)
    slow_ma_type = StringVar(window)
    slow_ma_type.set(SETTINGS.get('SLOW_MA_TYPE', 'SMA'))
    slow_ma_drop = OptionMenu(window, slow_ma_type, 'SMA', 'EMA', 'WMA')
    slow_ma_drop.grid(column=0, row=5)
    slow_ma_val = IntVar(value=SETTINGS.get('SLOW_MA', 8))
    ent_slow_ma = Entry(window, width=2, justify='right', textvariable=slow_ma_val)
    ent_slow_ma.grid(column=0, row=5, sticky=E)

    chk_rsi_var = IntVar()
    chk_rsi = Checkbutton(window, text='RSI', variable=chk_rsi_var, justify='left', anchor='w', command=enable_rsi)
    if SETTINGS.get('RSI_ENABLED', False) is True:
        chk_rsi.select()
    chk_rsi.grid(column=0, row=6, sticky=W)
    rsi_period_val = IntVar(value=SETTINGS.get('RSI_PERIOD', 14))
    ent_rsi_period = Entry(window, width=2, justify='right', textvariable=rsi_period_val)
    ent_rsi_period.config(state='normal' if chk_rsi_var.get() else 'disabled')
    ent_rsi_period.grid(column=0, row=6, sticky=E)
    lbl_rsi_period = Label(window, text='period')
    lbl_rsi_period.config(state='normal' if chk_rsi_var.get() else 'disabled')
    lbl_rsi_period.grid(column=0, row=6)
    lbl_rsi_call = Label(window, text='Call if RSI', justify='left')
    lbl_rsi_call.config(state='normal' if chk_rsi_var.get() else 'disabled')
    lbl_rsi_call.grid(column=0, row=7, sticky=W)
    rsi_upper_sign = StringVar(window)
    rsi_upper_sign.set(SETTINGS.get('RSI_CALL_SIGN', '>'))
    rsi_upper_drop = OptionMenu(window, rsi_upper_sign, '>', '<')
    rsi_upper_drop.config(state='normal' if chk_rsi_var.get() else 'disabled', disabledforeground='black')
    rsi_upper_drop.grid(column=0, row=7)
    rsi_upper_sign.trace_add('write', set_rsi_lower_sign)
    rsi_upper_val = IntVar(value=SETTINGS.get('RSI_UPPER', 70))
    ent_rsi_upper = Entry(window, width=2, justify='right', textvariable=rsi_upper_val)
    ent_rsi_upper.config(state='normal' if chk_rsi_var.get() else 'disabled')
    ent_rsi_upper.grid(column=0, row=7, sticky=E)
    rsi_upper_val.trace_add('write', set_rsi_lower)
    lbl_rsi_put = Label(window, text='Put if RSI', justify='left')
    lbl_rsi_put.config(state='normal' if chk_rsi_var.get() else 'disabled')
    lbl_rsi_put.grid(column=0, row=8, sticky=W)
    rsi_lower_sign = StringVar(window)
    rsi_lower_sign.set(get_rsi_put_sign(SETTINGS.get('RSI_CALL_SIGN', '>')))
    rsi_lower_drop = OptionMenu(window, rsi_lower_sign, '>', '<')
    rsi_lower_drop.config(state='disabled', disabledforeground='black')
    rsi_lower_drop.grid(column=0, row=8)
    rsi_lower_val = IntVar(value=get_rsi_lower(int(SETTINGS.get('RSI_UPPER', 70))))
    ent_rsi_lower = Entry(window, width=2, justify='right', textvariable=rsi_lower_val, state='disabled')
    ent_rsi_lower.grid(column=0, row=8, sticky=E)

    Label(window, text='   ').grid(column=1, row=0)

    Label(window, text='Options').grid(column=2, row=0)
    Label(window, text='Min payout %', justify='left').grid(column=2, row=3, sticky=W)
    ent_min_payout = Entry(window, width=2, justify='right', textvariable=IntVar(value=SETTINGS.get('MIN_PAYOUT', 92)))
    ent_min_payout.grid(column=2, row=3, sticky=E)

    chk_take_prof = IntVar()
    chk_take_profit = Checkbutton(window, text='Take profit $', variable=chk_take_prof, justify='left', anchor='w',
                                  command=enable_take_profit)
    if SETTINGS.get('TAKE_PROFIT_ENABLED', False) is True:
        chk_take_profit.select()
    chk_take_profit.grid(column=2, row=4, sticky=W)
    take_profit_val = IntVar(value=SETTINGS.get('TAKE_PROFIT', 100))
    ent_take_profit = Entry(window, width=3, justify='right', textvariable=take_profit_val)
    ent_take_profit.config(state='normal' if chk_take_prof.get() else 'disabled')
    ent_take_profit.grid(column=2, row=4, sticky=E)

    chk_stop_lo = IntVar()
    chk_stop_loss = Checkbutton(window, text='Stop loss $', variable=chk_stop_lo, justify='left', anchor='w',
                                command=enable_stop_loss)
    if SETTINGS.get('STOP_LOSS_ENABLED', False) is True:
        chk_stop_loss.select()
    chk_stop_loss.grid(column=2, row=5, sticky=W)
    stop_loss_val = IntVar(value=SETTINGS.get('STOP_LOSS', 50))
    ent_stop_loss = Entry(window, width=3, justify='right', textvariable=stop_loss_val)
    ent_stop_loss.config(state='normal' if chk_stop_lo.get() else 'disabled')
    ent_stop_loss.grid(column=2, row=5, sticky=E)

    chk_var = IntVar()
    chk_vice_versa = Checkbutton(window, text='Vice versa Call <-> Put', justify='left', variable=chk_var)
    if SETTINGS.get('VICE_VERSA', False) is True:
        chk_vice_versa.select()
    chk_vice_versa.grid(column=2, row=6, sticky=W)

    def enable_martingale():
        if chk_mar.get():
            ent_mar.config(state='normal')
        else:
            ent_mar.config(state='disabled')

    chk_mar = IntVar()
    chk_martingale = Checkbutton(window, text='Use Martingale list', justify='left', anchor='w',
                                 variable=chk_mar, command=enable_martingale)
    if SETTINGS.get('MARTINGALE_ENABLED', False) is True:
        chk_martingale.select()
    chk_martingale.grid(column=4, row=3, sticky=W)
    mar_value = ', '.join([str(v) for v in SETTINGS.get('MARTINGALE_LIST', [1, 3, 7, 15, 32, 67])])
    ent_mar = Entry(window, width=16, textvariable=StringVar(value=mar_value),
                    state='normal' if SETTINGS.get('MARTINGALE_ENABLED') else 'disabled')
    ent_mar.grid(column=4, row=4)

    def validate_int(value, min_=1, max_=10000):
        if not value.isdigit():
            return False
        if int(value) < min_ or int(value) > max_:
            return False
        return True

    def validate_list(value):
        try:
            cleanup_martingale_list(value)
        except:
            return False
        return True

    def run():
        error_variable.set('')
        if not validate_int(ent_fast_ma.get(), 1, 99):
            error_variable.set('Fast MA: should be number 1-99')
            return
        if not validate_int(ent_slow_ma.get(), 1, 99):
            error_variable.set('Slow MA: should be number 1-99')
            return
        if int(ent_fast_ma.get()) > int(ent_slow_ma.get()):
            error_variable.set('Fast MA > Slow MA')
            return
        if not validate_int(ent_min_payout.get(), 20, 92):
            error_variable.set('min Payout: should be number 20-92')
            return
        if chk_mar.get() and not validate_list(ent_mar.get()):
            error_variable.set('Martingale list: should be a comma separated list of increasing numbers')
            return
        if chk_rsi_var.get() and not validate_int(ent_rsi_period.get(), 1, 20):
            error_variable.set('RSI period: should be number 1-20')
            return
        if chk_rsi_var.get() and not validate_int(ent_rsi_upper.get(), 1, 99):
            error_variable.set('RSI: should be number 1-99')
            return
        if chk_take_prof.get() and not validate_int(ent_take_profit.get(), 1, 20000):
            error_variable.set('Take profit: should be number 1-20000')
            return
        if chk_stop_lo.get() and not validate_int(ent_stop_loss.get(), 1, 20000):
            error_variable.set('Stop loss: should be number 1-20000')
            return
        save_settings(
            FAST_MA=int(ent_fast_ma.get()),
            FAST_MA_TYPE=fast_ma_type.get(),
            SLOW_MA=int(ent_slow_ma.get()),
            SLOW_MA_TYPE=slow_ma_type.get(),
            MIN_PAYOUT=int(ent_min_payout.get()),
            VICE_VERSA=True if chk_var.get() else False,
            MARTINGALE_ENABLED=True if chk_mar.get() else False,
            MARTINGALE_LIST=ent_mar.get() if chk_mar.get() else mar_value,
            RSI_ENABLED=True if chk_rsi_var.get() else False,
            RSI_PERIOD=rsi_period_val.get() if chk_rsi_var.get() else SETTINGS.get('RSI_PERIOD', 14),
            RSI_UPPER=rsi_upper_val.get() if chk_rsi_var.get() else SETTINGS.get('RSI_UPPER', 70),
            RSI_CALL_SIGN=rsi_upper_sign.get() if chk_rsi_var.get() else SETTINGS.get('RSI_CALL_SIGN', '>'),
            TAKE_PROFIT_ENABLED=True if chk_take_prof.get() else False,
            TAKE_PROFIT=take_profit_val.get() if chk_take_prof.get() else SETTINGS.get('TAKE_PROFIT', 100),
            STOP_LOSS_ENABLED=True if chk_stop_lo.get() else False,
            STOP_LOSS=stop_loss_val.get() if chk_stop_lo.get() else SETTINGS.get('STOP_LOSS', 50),
        )
        window.destroy()
        return

    def on_close():
        window.destroy()
        sys.exit()

    error_variable = StringVar()
    lbl_error = Label(window, textvariable=error_variable, justify='left', anchor='w', fg='#f00')
    lbl_error.grid(column=0, columnspan=4, row=19, sticky=W)
    btn = Button(window, text="Start Bot", command=run)
    btn.grid(column=0, row=20)

    window.protocol("WM_DELETE_WINDOW", on_close)
    window.mainloop()

async def main():
    driver = await get_driver()
    driver.get(URL)
    while True:
        if not TRADING_ALLOWED:
            continue
        await websocket_log(driver)
        await check_indicators(driver)
        await check_deposit(driver)

if __name__ == '__main__':
    tkinter_run()
    read_settings()
    asyncio.run(main())