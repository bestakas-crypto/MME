# src/core/order_dispatcher.py
import time
from src.utils.logger import logger

class OrderDispatcher:
    def __init__(self, broker):
        self.broker = broker
        self.pending_order_info = None # 대기 중인 주문 상세 정보

    def execute_entry(self, cmd):
        """지정가 주문 발주 및 대기 정보 저장"""
        order_no = self.broker.place_order(cmd)
        if order_no:
            self.pending_order_info = {
                'order_no': order_no,
                'symbol': cmd['SYMBOL'],
                'side': cmd['SIDE'],
                'quantity': cmd['QUANTITY'],
                'timestamp': time.time()
            }
            logger.info(f"Dispatcher: Entry Order Pending [{order_no}]")
            return True
        return False

    def check_entry_filled(self, symbol):
        """브로커의 실제 잔고(SSOT)를 조회하여 체결 여부 확인"""
        pos = self.broker.get_position(symbol)
        
        # 잔고 수량이 존재하면 체결된 것으로 간주
        if pos and pos['net_qty'] > 0:
            logger.info(f"Dispatcher: Entry Filled Detected for {symbol}")
            # 체결 확인되었으므로 펜딩 정보 삭제
            self.pending_order_info = None
            return pos
            
        return None
