"""
Модуль для работы с Elasticsearch.

Предоставляет функции для подключения к Elasticsearch, индексации документов,
поиска аналогов оборудования и импорта прайс-листов из Excel/CSV файлов.
"""

import os
from typing import Optional

import pandas as pd
from elasticsearch import Elasticsearch, exceptions, helpers


def get_es_client() -> Elasticsearch:
    """
    Возвращает клиент Elasticsearch, подключённый к 127.0.0.1:9200.

    Returns:
        Клиент Elasticsearch.

    Raises:
        ConnectionError: Если не удалось подключиться к Elasticsearch.
    """
    try:
        client = Elasticsearch("http://127.0.0.1:9200")
        # Проверяем подключение
        if not client.ping():
            raise ConnectionError(
                "Не удалось подключиться к Elasticsearch по адресу 127.0.0.1:9200"
            )
        return client
    except Exception as e:
        raise ConnectionError(
            f"Ошибка подключения к Elasticsearch: {e}"
        ) from e


def index_document(
    index: str, doc_id: str, body: dict, client: Optional[Elasticsearch] = None
) -> dict:
    """
    Индексирует один документ в Elasticsearch.

    Args:
        index: Имя индекса для индексации.
        doc_id: Уникальный идентификатор документа.
        body: Тело документа в виде словаря.
        client: Клиент Elasticsearch. Если не передан, создаётся новый.

    Returns:
        Словарь с результатом операции индексации.

    Raises:
        ConnectionError: Если не удалось подключиться к Elasticsearch.
        ValueError: Если индекс не существует.
    """
    if client is None:
        client = get_es_client()

    try:
        # Проверяем существование индекса
        if not client.indices.exists(index=index):
            raise ValueError(f"Индекс '{index}' не существует")

        result = client.index(index=index, id=doc_id, document=body)
        return result.body
    except exceptions.ConnectionError as e:
        raise ConnectionError(f"Ошибка подключения к Elasticsearch: {e}") from e
    except exceptions.NotFoundError as e:
        raise ValueError(f"Индекс '{index}' не найден: {e}") from e


def create_index(index: str = "equipment", client: Optional[Elasticsearch] = None) -> dict:
    """
    Создаёт индекс Elasticsearch с настройками для русского текста.

    Создаёт индекс с анализатором, поддерживающим русскую морфологию
    (используется встроенный анализатор 'russian' для токенизации и стемминга).
    Если индекс уже существует, функция возвращает информацию о нём без ошибок.

    Args:
        index: Имя создаваемого индекса. По умолчанию 'equipment'.
        client: Клиент Elasticsearch. Если не передан, создаётся новый.

    Returns:
        Словарь с результатом создания индекса:
        - "acknowledged": подтверждение создания (True/False)
        - "shards_acknowledged": подтверждение создания шардов (True/False)
        - "index": имя созданного индекса

    Raises:
        ConnectionError: Если не удалось подключиться к Elasticsearch.
    """
    if client is None:
        client = get_es_client()

    try:
        # Проверяем, существует ли уже индекс
        if client.indices.exists(index=index):
            return {
                "acknowledged": True,
                "shards_acknowledged": True,
                "index": index,
                "info": f"Индекс '{index}' уже существует",
            }

        # Настройки индекса с русским анализатором
        body = {
            "mappings": {
                "properties": {
                    "name": {
                        "type": "text",
                        "analyzer": "russian",
                        "fields": {
                            "keyword": {
                                "type": "keyword",
                            }
                        },
                    },
                    "наименование": {
                        "type": "text",
                        "analyzer": "russian",
                        "fields": {
                            "keyword": {
                                "type": "keyword",
                            }
                        },
                    },
                    "price": {
                        "type": "float",
                    },
                    "supplier": {
                        "type": "text",
                        "analyzer": "russian",
                    },
                    "description": {
                        "type": "text",
                        "analyzer": "russian",
                    },
                }
            },
        }

        result = client.indices.create(index=index, body=body)
        return result.body

    except exceptions.ConnectionError as e:
        raise ConnectionError(f"Ошибка подключения к Elasticsearch: {e}") from e
    except exceptions.RequestError as e:
        raise ValueError(f"Ошибка при создании индекса '{index}': {e}") from e


def search_analogs(
    query_name: str,
    index: str = "equipment",
    top_k: int = 5,
    client: Optional[Elasticsearch] = None,
) -> list:
    """
    Выполняет поиск аналогов оборудования по полю "name" или "наименование".

    Осуществляет полнотекстовый поиск по полю "name" (или "наименование", если
    поле "name" отсутствует) и возвращает топ-K наиболее релевантных результатов.

    Args:
        query_name: Строка запроса для поиска по полю "name" или "наименование".
        index: Имя индекса для поиска. По умолчанию 'equipment'.
        top_k: Количество возвращаемых результатов. По умолчанию 5.
        client: Клиент Elasticsearch. Если не передан, создаётся новый.

    Returns:
        Список словарей с ключами "name", "price", "supplier" и любыми другими,
        которые есть в документе. Каждый словарь представляет найденный документ.

    Raises:
        ConnectionError: Если не удалось подключиться к Elasticsearch.
        ValueError: Если индекс не существует.
    """
    if client is None:
        client = get_es_client()

    try:
        # Проверяем существование индекса
        if not client.indices.exists(index=index):
            raise ValueError(f"Индекс '{index}' не существует")

        # Определяем поле для поиска (name или наименование)
        # Используем multi_match для поиска по обоим полям
        query = {
            "query": {
                "multi_match": {
                    "query": query_name,
                    "fields": ["name", "наименование"],
                    "operator": "or",
                }
            },
            "size": top_k,
        }

        result = client.search(index=index, body=query)

        # Извлекаем результаты
        hits = result["hits"]["hits"]
        analogs = []
        for hit in hits:
            source = hit["_source"]
            # Формируем результат со всеми полями, но с приоритетом name/наименование
            analog = {}
            # Добавляем name или наименование как основное поле
            if "name" in source:
                analog["name"] = source["name"]
            elif "наименование" in source:
                analog["name"] = source["наименование"]
            else:
                analog["name"] = ""

            # Добавляем price, supplier и любые другие поля
            for key, value in source.items():
                if key not in analog:
                    analog[key] = value

            analogs.append(analog)

        return analogs

    except exceptions.ConnectionError as e:
        raise ConnectionError(f"Ошибка подключения к Elasticsearch: {e}") from e
    except exceptions.NotFoundError as e:
        raise ValueError(f"Индекс '{index}' не найден: {e}") from e


def index_price_list(
    file_path: str,
    index: str = "equipment",
    client: Optional[Elasticsearch] = None,
    chunk_size: int = 100,
) -> dict:
    """
    Индексирует прайс-лист из Excel или CSV файла в Elasticsearch.

    Читает файл с помощью pandas и индексирует каждую строку как отдельный документ.
    Поддерживаются файлы с расширениями .xlsx, .xls, .csv.

    Если в файле есть колонка "name" или "наименование", она будет использоваться
    как ключевое поле для поиска через search_analogs().

    Args:
        file_path: Путь к файлу прайс-листа (Excel или CSV).
        index: Имя индекса для индексации. По умолчанию 'equipment'.
        client: Клиент Elasticsearch. Если не передан, создаётся новый.
        chunk_size: Размер пакета для пакетной индексации. По умолчанию 100.

    Returns:
        Словарь с результатами индексации:
        - "indexed": количество успешно проиндексированных документов
        - "errors": список ошибок (если есть)

    Raises:
        ConnectionError: Если не удалось подключиться к Elasticsearch.
        ValueError: Если индекс не существует или файл не найден.
        FileNotFoundError: Если файл не найден.
    """
    if client is None:
        client = get_es_client()

    try:
        # Проверяем существование индекса
        if not client.indices.exists(index=index):
            raise ValueError(f"Индекс '{index}' не существует")

        # Читаем файл
        try:
            if file_path.endswith((".xlsx", ".xls")):
                df = pd.read_excel(file_path)
            elif file_path.endswith(".csv"):
                df = pd.read_csv(file_path)
            else:
                raise ValueError(
                    f"Неподдерживаемый формат файла: {file_path}. "
                    "Поддерживаются .xlsx, .xls, .csv"
                )
        except FileNotFoundError:
            raise FileNotFoundError(f"Файл не найден: {file_path}")
        except Exception as e:
            raise ValueError(f"Ошибка чтения файла: {e}") from e

        # Нормализуем названия колонок: если есть "наименование", добавляем "name"
        columns_lower = [col.lower().strip() for col in df.columns]
        if "наименование" in columns_lower and "name" not in columns_lower:
            # Находим оригинальное название колонки
            orig_col = [col for col in df.columns if col.lower().strip() == "наименование"][0]
            df["name"] = df[orig_col]

        # Подготавливаем документы для индексации
        documents = []
        for idx, row in df.iterrows():
            doc = row.to_dict()
            # Генерируем doc_id на основе индекса и имени (если есть) или индекса
            if "name" in doc:
                doc_id = f"{index}_{doc['name']}_{idx}"
            else:
                doc_id = f"{index}_{idx}"
            documents.append(
                {
                    "_index": index,
                    "_id": str(doc_id),
                    "_source": doc,
                }
            )

        # Пакетная индексация
        result = helpers.bulk(
            client=client,
            actions=documents,
            chunk_size=chunk_size,
            raise_on_error=False,
            raise_on_exception=False,
        )

        return {
            "indexed": result[0],
            "errors": result[1] if isinstance(result[1], list) else [],
        }

    except exceptions.ConnectionError as e:
        raise ConnectionError(f"Ошибка подключения к Elasticsearch: {e}") from e
    except exceptions.NotFoundError as e:
        raise ValueError(f"Индекс '{index}' не найден: {e}") from e


if __name__ == "__main__":
    import sys
    import tempfile
    import time

    print("=" * 60)
    print("Тестирование elasticsearch_client.py")
    print("=" * 60)

    # 1. Подключение к Elasticsearch
    print("\n1. Подключение к Elasticsearch...")
    try:
        client = get_es_client()
        print("   ✓ Успешное подключение к 127.0.0.1:9200")
    except ConnectionError as e:
        print(f"   ✗ Ошибка подключения: {e}")
        print("   Убедитесь, что Elasticsearch запущен на 127.0.0.1:9200")
        sys.exit(1)

    # 2. Создание индекса
    test_index = "test_equipment"
    print(f"\n2. Создание индекса '{test_index}'...")
    try:
        # Удаляем индекс, если он существует, для чистоты теста
        if client.indices.exists(index=test_index):
            client.indices.delete(index=test_index)
            print(f"   ✓ Удалён существующий индекс '{test_index}'")

        result = create_index(index=test_index, client=client)
        print(f"   ✓ Индекс создан: {result}")
    except Exception as e:
        print(f"   ✗ Ошибка создания индекса: {e}")
        sys.exit(1)

    # 3. Индексация тестовых данных
    print(f"\n3. Индексация тестовых документов...")
    test_documents = [
        {
            "doc_id": "test_1",
            "body": {
                "name": "Насос циркуляционный Grundfos UPS 25-40",
                "price": 12500.0,
                "supplier": "ООО 'ТеплоСнаб'",
                "description": "Циркуляционный насос для систем отопления",
            },
        },
        {
            "doc_id": "test_2",
            "body": {
                "name": "Насос циркуляционный Wilo Star-RS 25/4",
                "price": 9800.0,
                "supplier": "ИП 'Водолей'",
                "description": "Насос для горячего водоснабжения",
            },
        },
        {
            "doc_id": "test_3",
            "body": {
                "name": "Котёл газовый Baxi Eco Four 24",
                "price": 45000.0,
                "supplier": "ООО 'ГазТехника'",
                "description": "Двухконтурный газовый котёл",
            },
        },
    ]

    try:
        for doc in test_documents:
            result = index_document(
                index=test_index,
                doc_id=doc["doc_id"],
                body=doc["body"],
                client=client,
            )
            print(f"   ✓ Проиндексирован документ {doc['doc_id']}: {doc['body']['name']}")
    except Exception as e:
        print(f"   ✗ Ошибка индексации: {e}")
        sys.exit(1)

    # Небольшая задержка для обновления индекса
    time.sleep(1)

    # 4. Поиск аналогов
    print(f"\n4. Поиск аналогов по запросу 'насос циркуляционный'...")
    try:
        results = search_analogs(
            query_name="насос циркуляционный",
            index=test_index,
            top_k=5,
            client=client,
        )
        print(f"   ✓ Найдено {len(results)} результатов:")
        for i, result in enumerate(results, 1):
            print(f"   {i}. {result.get('name', 'N/A')} - {result.get('price', 'N/A')} руб. ({result.get('supplier', 'N/A')})")
    except Exception as e:
        print(f"   ✗ Ошибка поиска: {e}")
        sys.exit(1)

    # 5. Тест импорта из CSV
    print(f"\n5. Тест импорта прайс-листа из CSV...")
    try:
        # Создаём временный CSV файл для теста
        with tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False, encoding='utf-8') as f:
            csv_content = """name,price,supplier,description
Дрель ударная Makita HP1640,4500,ООО 'Инструмент',Ударная дрель 680Вт
Перфоратор Bosch GBH 2-26,12000,ИП 'СтройМастер',Перфоратор SDS-Plus"""
            f.write(csv_content)
            csv_path = f.name

        result = index_price_list(
            file_path=csv_path,
            index=test_index,
            client=client,
        )
        print(f"   ✓ Импортировано {result['indexed']} документов из CSV")
        if result['errors']:
            print(f"   ⚠ Ошибки при импорте: {result['errors']}")

        # Удаляем временный файл
        os.unlink(csv_path)
    except Exception as e:
        print(f"   ✗ Ошибка импорта: {e}")
        sys.exit(1)

    # 6. Тест с колонкой "наименование"
    print(f"\n6. Тест импорта с колонкой 'наименование'...")
    try:
        with tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False, encoding='utf-8') as f:
            csv_content = """наименование,price,supplier
Кран шаровой 1/2",500,ООО 'Сантехника'
Вентиль 3/4",350,ИП 'Водоканал'"""
            f.write(csv_content)
            csv_path = f.name

        result = index_price_list(
            file_path=csv_path,
            index=test_index,
            client=client,
        )
        print(f"   ✓ Импортировано {result['indexed']} документов с колонкой 'наименование'")

        # Проверяем, что поиск работает по полю "наименование"
        time.sleep(1)
        results = search_analogs(
            query_name="кран",
            index=test_index,
            top_k=5,
            client=client,
        )
        print(f"   ✓ Поиск по 'кран' нашёл {len(results)} результатов")
        for r in results:
            print(f"     - {r.get('name', 'N/A')}: {r.get('price', 'N/A')} руб.")

        os.unlink(csv_path)
    except Exception as e:
        print(f"   ✗ Ошибка: {e}")
        sys.exit(1)

    print("\n" + "=" * 60)
    print("Все тесты завершены успешно!")
    print("=" * 60)