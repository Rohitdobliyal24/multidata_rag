from fastapi import HTTPException,UploadFile
from typing import Optional, List
import logging
from pathlib import Path
from typing import List,Dict,Any,Tuple
from pinecone.grpc import PineconeGRPC

from app.services.s3_storage import S3StorageBackend
from app.services.storage_backend import StorageBackend

logger = logging.getLogger("rag_app.docling_service")

class Settings:
    def __init__(self):
        self.App_name ="Multi Modal Rag"
    @property
    def app_name(self):
        return self.App_name
settings = Settings()
print(settings.app_name)
class ValidationError(Exception):
    """Custom validation error exception."""
    pass
class QueryValidator:
    MIN_QUERY_LENGTH = 3
    MAX_QUERY_LENGTH = 1000
    @staticmethod
    def validate_query(query: str) -> None:
        if not query or not query.strip():
            raise ValidationError("Query cannot be empty or whitespace")

def setup_logging(log_level:str="INFO") -> logging.Logger:
    logger = logging.getLogger("rag_app")
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))
    if logger.handlers:
        return logger
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    return logger


try:
    from docling.document_converter import DocumentConverter
    from docling.chunking import HybridChunker
    from docling_core.transforms.chunker.tokenizer.openai import OpenAITokenizer
    DOCLING_AVAILABLE = True
except ImportError as e:
    logger.warning(f"Docling not available: {e}")
    DOCLING_AVAILABLE = False

def convert_document(file_path:str):
    try:
        logger.info(f"Converting document: {Path(file_path).name}")
        converter = DocumentConverter()
        result = converter.convert(file_path)
        logger.info(f"Document conversion successful: {Path(file_path).name}")
        return result.document
    
    except Exception as e:
        logger.error(f"Document conversion failed: {e}")
        raise Exception(f"Document conversion failed: {str(e)}")
    
def fallback_to_unstructured(file_path:str,chunk_size:int=512)->List[Dict[str,Any]]:
    try:
        from app.services.document_service import parse_document,chunk_text
        text=parse_document(file_path)
        chunks=chunk_text(text,chunk_size,overlap=50)
        for chunk in chunks:
            chunk['headings']=[]
        return chunk
    except Exception as e:
        raise Exception(f"Fallback chunking complete")
from openai import AsyncOpenAI
class EmbeddingService:
    def __init__(self, api_key: str | None = None, query_cache_service=None):
        """
        Initialize the embedding service.

        Args:
            api_key: OpenAI API key (optional, uses settings if not provided)
            query_cache_service: Optional QueryCacheService for embedding caching
        """
        self.api_key = api_key or settings.OPENAI_API_KEY
        if not self.api_key:
            raise ValueError("OpenAI API key is required. Set OPENAI_API_KEY in .env file.")

        self.client = AsyncOpenAI(api_key=self.api_key)
        self.model = "text-embedding-3-small"  # 1536 dimensions
        self.dimensions = 1536
        self.query_cache_service = query_cache_service  # Optional cache service
    async def generate_embeddings(self,texts:list[str])->Tuple[List[List[float]],Optional[Dict]]:
        if not texts:
            return [],None
        if self.query_cache_service and self.query_cache_service.enabled:
            embeddings = []
            texts_to_generate = []
            text_indices = []  # Track original indices for uncached texts
            cache_hits = 0
            cache_misses = 0
            for i,text in enumerate(texts):
                cache_key =self.query_cache_service.get_embedding_key(text)
                cached =self.query_cache_service.get(cache_key,cache_type="embedding")
                if cached and "embedding" in cached:
                    embeddings.append(cached["embeding"])
                    cache_hits+=1
                
            if texts_to_generate:
                embeddings =[item.embedding for item in response.data]
class VectorService:
    def __init__(self,api_key:str|None=None):
        self.api_key=api_key
        if not self.api_key:
            raise ValueError("Pinecone API no")
        self.environment = settings.PINECONE_ENVIRONMENT
        self.index_name = settings.PINECONE_INDEX_NAME

        # Initialize Pinecone client with gRPC for better performance
        self.pc = PineconeGRPC(api_key=self.api_key)
        self.index = None
    def connect_to_index(self):
        try:
            existing_index = self.pc.list_indexes()
            index_name = [idx['name'] for idx in existing_index]
            if self.index_name not in index_name:
                self.pc.create_index(
                    
                )
            index_decription =self.pc.describe_index(name=self.index_name)
            self.index = self.pc.Index(host=index_decription.host)
            
        except Exception as e:
            raise Exception(f"Connected to Pinecode index")
    def add_documents(
        self,
        chunks: List[Dict[str,Any]],
        embeddings: List[List[float]],
        filename: str,
        namespace: str = "default"
    ):
        if not self.index:
            self.connect_to_index()
        if len(chunks) != len(embeddings):
            raise ValueError("Number of chunks and embeddings must match")
        try:
            vector_to_upsert=[]
            for i,(chunk,embeddings) in enumerate(zip(chunks,embeddings)):
                vector_id = f"{filename}_{i}"
                import json
                metadata = {
                    "text": chunk["text"],
                    "metadata": chunk.get("metadata", {})
                }
                vector_to_upsert.append((vector_id,embeddings,metadata))
            batch_size = 100
            for i in range(0, len(vector_to_upsert), batch_size):
                batch = vector_to_upsert[i:i + batch_size]
                self.index.upsert(vectors=batch,namespace=namespace)
            logger.info(f"Upserted {len(vector_to_upsert)} vectors to Pinecone index: {self.index_name}")
        except Exception as e:
            raise Exception(f"Failed to upsert vectors to Pinecone index: {str(e)}")
                    
class CacheService:
    def __init__(self,storage_backend:Optional[StorageBackend]=None):
        if storage_backend is None:
            backend_type = getattr(settings,"STORAGE_BACKEND","local").tolower()()
            if backend_type == "s3":
                try:
                    self.storage=S3StorageBackend()
                except Exception as e:
                    logger.error(f"S3 Storage backend initialization failed: {e}")
                    raise Exception(f"S3 Storage backend initialization failed: {str(e)}")
class RAGService:
    def __init__(self,api_key:str|None=None,query_cache_service:Optional[CacheService]=None):
        self.api_key=api_key or settings.OPENAI_API_KEY
        if not self.api_key:
            raise ValueError("No OpenAPI key")
        self.embedding_service = EmbeddingService(api_key=self.api_key, query_cache_service=query_cache_service)
        
    async def generate_answer(self,question:str,top_k:int=3,namespace:str="default",include_sources:bool=True)->Dict[str,Any]:
        try:
            embeddings, embedding_usage=await self.embedding_service.generate_embeddings([question])
            query_embedding = embeddings[0]
            search_results = await self.vector_service.search(
                query_embedding=query_embedding,
                top_k=top_k,
                namespace=namespace
            )
            chunks= search_results.get("matches",[])
            response = await self.llm_client.chat.completions.create(
                model=self.model,
                
            )
        except Exception as e:
            raise Exception(f"RAG generation failed: {str(e)}")  
        

        