"""Port interfaces (contracts) for each provider family."""

from .accounting import AccountingPort
from .ads import AdsPort, AdsReportingPort
from .appstore import AppStorePort
from .base import BasePort
from .courier import CourierPort
from .devops import DevOpsPort
from .dns import DnsPort
from .email import EmailPort
from .erp import ErpPort
from .feed import FeedPort
from .hosting import HostingPort
from .llm import LLMPort
from .messaging import MessagingPort
from .monitoring import MonitoringPort
from .network import NetworkPort
from .payment import PaymentPort
from .shop import ShopPort
from .social import SocialPort
from .storage import FileInfo, StoragePort

__all__ = [
    "AccountingPort",
    "AdsPort",
    "AdsReportingPort",
    "AppStorePort",
    "BasePort",
    "CourierPort",
    "DevOpsPort",
    "DnsPort",
    "EmailPort",
    "ErpPort",
    "FeedPort",
    "FileInfo",
    "HostingPort",
    "LLMPort",
    "MessagingPort",
    "MonitoringPort",
    "NetworkPort",
    "PaymentPort",
    "ShopPort",
    "SocialPort",
    "StoragePort",
]
