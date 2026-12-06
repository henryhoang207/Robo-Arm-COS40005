"""Kiểm thử có chủ đích: gửi 2 yêu cầu có tư thế robot sai, STM32 thật phải từ chối; chunk không được trả về laptop.
Trong WSL, thư mục repo nhóm: PYTHONPATH=. ~/libero/bin/python <đường dẫn>/reject_test.py"""
import json, time, urllib.request
import numpy as np
from demo_bridge.board import BoardClient, BoardError


def stm():
    s = json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/status', timeout=5))['stm32']
    return {k: s[k] for k in ('chunks_accepted', 'chunks_rejected', 'last_reject')}


img, mat = np.zeros((256, 256, 3), np.uint8), np.diag([1., -1., -1.])
print(time.strftime('%Y-%m-%d %H:%M:%S'), 'trước:', stm())
for label, pos in (('đầu kẹp khai báo cách đế hơn 3 m', [3.0, 0.0, 1.17]),
                   ('đầu kẹp khai báo lệch xa điểm đầu của quỹ đạo', [-0.21, 0.45, 1.60])):
    try:
        with BoardClient('127.0.0.1').connect() as s:
            s.infer(img, img, 'put the bowl on the plate', np.array(pos), mat)
        print(label, '-> NHẬN (không mong đợi)')
    except BoardError as e:
        print(label, '->', e.code + ':', e.message)
print('sau:', stm())
