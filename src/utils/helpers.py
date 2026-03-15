# src/utils/helpers.py
from src.utils.logger import logger

def validate_order_data(cmd_data):
    """주문 데이터의 존재 여부와 타입을 엄격하게 검증"""
    try:
        # 1. 필수 키 존재 및 타입 변환 (KeyError, ValueError 동시 방어)
        validated = {
            'SYMBOL': str(cmd_data['SYMBOL']),
            'COMMAND_ID': str(cmd_data['COMMAND_ID']),
            'SIDE': int(cmd_data['SIDE']),
            'ENTRY_PRICE': float(cmd_data['ENTRY_PRICE']),
            'QUANTITY': int(cmd_data['QUANTITY']),
            'TARGET_PROFIT_KRW': int(cmd_data['TARGET_PROFIT_KRW']),
            'STOP_LOSS_KRW': int(cmd_data['STOP_LOSS_KRW'])
        }

        # 2. 비즈니스 로직 검증
        if validated['SIDE'] not in [1, 5, 0]:
            raise ValueError(f"Invalid SIDE: {validated['SIDE']}")
        if validated['QUANTITY'] <= 0 or validated['ENTRY_PRICE'] <= 0:
            raise ValueError("QUANTITY/PRICE must be positive")
        if validated['TARGET_PROFIT_KRW'] <= 0 or validated['STOP_LOSS_KRW'] <= 0:
            raise ValueError("TP/SL must be positive")

        return validated # 검증된 사전 반환 (문자열이 아닌 실제 숫자 타입)

    except KeyError as e:
        logger.error(f"Validation Failed: Missing Key {e}")
    except ValueError as e:
        logger.error(f"Validation Failed: Invalid Value {e}")
    except Exception as e:
        logger.error(f"Validation Failed: Unexpected Error {e}")
    
    return None