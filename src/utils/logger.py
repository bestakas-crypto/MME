# src/utils/logger.py
import logging
import os

def setup_logger():
    """전역 로거 설정 (표준 출력 + 파일 기록 선택 가능)"""
    logger = logging.getLogger("MME")
    if not logger.handlers:
        logger.setLevel(logging.INFO)
        formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s - %(message)s')
        
        # 콘솔 출력 전용
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)
        
    return logger

logger = setup_logger()