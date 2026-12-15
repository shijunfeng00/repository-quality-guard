#ifndef RQGTEST_RESULT_V1_H
#define RQGTEST_RESULT_V1_H
/* Optional, header-only C11/C++17 reporter for native TestUnit ledgers.
 * Does not invoke a production entrypoint and has no external runtime deps.
 * Source and executable hashes are read from actual files at export time.
 */
#include <rqgtest/testcase.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct rqgtest_v1_provenance {
    const char *case_id;
    const char *target;
    const char *language; /* exactly "c" or "cpp" */
    const char *source_file;
    const char *executable_file;
    const char *compiler;
    const char *build_configuration;
} rqgtest_v1_provenance;

/* Native CTest runners MUST return nonzero when a Case has FAIL or INVALID.
 * Report serialization success is NOT the same as behavioral test success. */
static inline int rqgtest_v1_exit_code(const rqgtest_sample_result *samples,size_t n,const char *invalid) {
    if(!samples||!n||invalid)return 1;
    for(size_t i=0;i<n;i++)if(samples[i].status!=RQGTEST_PASS)return 1;
    return 0;
}

/* SHA-256 implementation of the published FIPS 180-4 compression function.
 * Every input file is processed in constant memory, not loaded wholesale. */
typedef struct rqgtest_sha256_state {
    uint32_t h[8];
    uint64_t len;
    unsigned char block[64];
    size_t used;
} rqgtest_sha256_state;
static inline uint32_t rqgtest_ror32(uint32_t v, unsigned n) { return (v >> n) | (v << (32u - n)); }
static inline void rqgtest_sha256_chunk(rqgtest_sha256_state *s, const unsigned char *block) {
    static const uint32_t k[64] = {
        0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
        0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
        0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
        0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
        0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
        0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
        0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
        0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u};
    uint32_t w[64];
    for (unsigned j=0;j<16;j++) w[j]=((uint32_t)block[j*4]<<24)|((uint32_t)block[j*4+1]<<16)|((uint32_t)block[j*4+2]<<8)|block[j*4+3];
    for (unsigned j=16;j<64;j++) {
        uint32_t v=w[j-15],u=w[j-2];
        w[j]=(rqgtest_ror32(u,17)^rqgtest_ror32(u,19)^(u>>10))+w[j-7]+
             (rqgtest_ror32(v,7)^rqgtest_ror32(v,18)^(v>>3))+w[j-16];
    }
    uint32_t a=s->h[0],b=s->h[1],c=s->h[2],d=s->h[3],e=s->h[4],f=s->h[5],g=s->h[6],h=s->h[7];
    for(unsigned j=0;j<64;j++){
        uint32_t t1=h+(rqgtest_ror32(e,6)^rqgtest_ror32(e,11)^rqgtest_ror32(e,25))+
                    ((e&f)^(~e&g))+k[j]+w[j];
        uint32_t t2=(rqgtest_ror32(a,2)^rqgtest_ror32(a,13)^rqgtest_ror32(a,22))+
                    ((a&b)^(a&c)^(b&c));
        h=g;g=f;f=e;e=d+t1;d=c;c=b;b=a;a=t1+t2;
    }
    s->h[0]+=a;s->h[1]+=b;s->h[2]+=c;s->h[3]+=d;
    s->h[4]+=e;s->h[5]+=f;s->h[6]+=g;s->h[7]+=h;
}
static inline void rqgtest_sha256_init(rqgtest_sha256_state *s) {
    static const uint32_t init[8]={0x6a09e667u,0xbb67ae85u,0x3c6ef372u,0xa54ff53au,
                                    0x510e527fu,0x9b05688cu,0x1f83d9abu,0x5be0cd19u};
    memcpy(s->h,init,sizeof(init));s->len=0;s->used=0;
}
static inline void rqgtest_sha256_add(rqgtest_sha256_state *s,const unsigned char *buf,size_t n) {
    for(size_t i=0;i<n;i++) {
        s->block[s->used++]=buf[i];s->len++;
        if(s->used==64){rqgtest_sha256_chunk(s,s->block);s->used=0;}
    }
}
static inline void rqgtest_sha256_final(rqgtest_sha256_state *s,char hash[65]) {
    uint64_t bits=s->len*8u;
    unsigned char pad=0x80u,zero=0;
    rqgtest_sha256_add(s,&pad,1);
    while(s->used!=56)rqgtest_sha256_add(s,&zero,1);
    unsigned char size[8];for(unsigned i=0;i<8;i++)size[7-i]=(unsigned char)(bits>>(i*8));
    rqgtest_sha256_add(s,size,8);
    static const char hex[]="0123456789abcdef";
    for(unsigned i=0;i<8;i++)for(unsigned j=0;j<4;j++){
        unsigned char v=(unsigned char)(s->h[i]>>(24u-8u*j));
        hash[(i*4+j)*2]=hex[v>>4];hash[(i*4+j)*2+1]=hex[v&15u];
    }
    hash[64]='\0';
}
static inline int rqgtest_file_sha256(const char *path,char hash[65]) {
    if(!path||!*path)return 0;
    FILE *f=fopen(path,"rb");if(!f)return 0;
    rqgtest_sha256_state s;rqgtest_sha256_init(&s);
    unsigned char buf[8192];size_t n;
    while((n=fread(buf,1,sizeof(buf),f))>0)rqgtest_sha256_add(&s,buf,n);
    int ok=!ferror(f); if(fclose(f)!=0)ok=0;
    if(!ok)return 0;
    rqgtest_sha256_final(&s,hash);return 1;
}
/* A JSON string writer that quotes every control byte and escape character.
 * Paths and diagnostic strings must be valid UTF-8 for protocol-v1 JSON. */
static inline void rqgtest_json_string(FILE *out,const char *value) {
    fputc('"',out);
    for(const unsigned char *p=(const unsigned char*)value;*p;p++) {
        switch(*p) {
        case '"': fputs("\\\"",out);break;case '\\':fputs("\\\\",out);break;
        case '\n':fputs("\\n",out);break;case '\r':fputs("\\r",out);break;
        case '\t':fputs("\\t",out);break;
        default:
            if(*p<32)fprintf(out,"\\u%04x",(unsigned)*p);
            else fputc(*p,out);
        }
    }
    fputc('"',out);
}
static inline int rqgtest_valid_utf8(const char *value) {
    const unsigned char *p=(const unsigned char*)value;
    while(*p) {
        if(*p<0x80u){p++;continue;}
        unsigned n=0;uint32_t cp=0;
        if(*p>=0xc2u&&*p<=0xdfu){n=1;cp=*p&0x1fu;}
        else if(*p>=0xe0u&&*p<=0xefu){n=2;cp=*p&0x0fu;}
        else if(*p>=0xf0u&&*p<=0xf4u){n=3;cp=*p&0x07u;}
        else return 0;
        p++;
        for(unsigned j=0;j<n;j++) {
            if(!*p||(*p&0xc0u)!=0x80u)return 0;
            cp=(cp<<6)|(*p&0x3fu);p++;
        }
        if(cp<=(n==1?0x7fu:n==2?0x7ffu:0xffffu)||
           cp>0x10ffffu||(cp>=0xd800u&&cp<=0xdfffu))return 0;
    }
    return 1;
}
/* Return 1 only if a complete v1 report is written. Invalid sources/ledger
 * cannot silently become successful reports. Reporter does not own FILE*. */
static inline int rqgtest_write_result_v1(FILE *out,const rqgtest_v1_provenance *p,
                 const rqgtest_sample_result *samples,size_t count,const char *invalid) {
    if(!out||!p||!samples||!count||!p->case_id||!*p->case_id||!p->target||!*p->target||
       !p->compiler||!*p->compiler||!p->build_configuration||!*p->build_configuration||
       !p->source_file||!p->executable_file||strcmp(p->source_file,p->executable_file)==0||
       !(p->language&&(strcmp(p->language,"c")==0||strcmp(p->language,"cpp")==0)))return 0;
    if(strlen(p->case_id)>400||!rqgtest_valid_utf8(p->case_id)||!rqgtest_valid_utf8(p->target)||
       !rqgtest_valid_utf8(p->source_file)||!rqgtest_valid_utf8(p->executable_file)||
       !rqgtest_valid_utf8(p->compiler)||!rqgtest_valid_utf8(p->build_configuration)||
       (invalid&&!rqgtest_valid_utf8(invalid)))return 0;
    char build[1024];
    int nb=snprintf(build,sizeof(build),"%s | %s",p->compiler,p->build_configuration);
    if(nb<0||(size_t)nb>=sizeof(build))return 0;
    size_t passed=0;
    for(size_t i=0;i<count;i++) {
        if(samples[i].status==RQGTEST_PASS)passed++;
        else if(samples[i].status!=RQGTEST_FAIL&&samples[i].status!=RQGTEST_INVALID)return 0;
        if(!samples[i].detail||!rqgtest_valid_utf8(samples[i].detail))return 0;
    }
    char source[65],executable[65];
    if(!rqgtest_file_sha256(p->source_file,source)||!rqgtest_file_sha256(p->executable_file,executable))return 0;
    fputs("{\"protocol_version\":\"rqgtest/result/v1\",\"executor\":\"rqgtest/native\",\"language\":",out);
    rqgtest_json_string(out,p->language);
    fputs(",\"target\":",out);rqgtest_json_string(out,p->target);
    fputs(",\"environment\":{\"runtime\":\"native\",\"platform\":",out);
#if defined(_WIN32)
    rqgtest_json_string(out,"windows/native");
#elif defined(__APPLE__)
    rqgtest_json_string(out,"darwin/native");
#elif defined(__linux__)
    rqgtest_json_string(out,"linux/native");
#else
    rqgtest_json_string(out,"other/native");
#endif
    fputs(",\"compiler\":",out);
    rqgtest_json_string(out,build);
    fprintf(out,"},\"passed\":%zu,\"total\":%zu,\"succeeded\":%s,\"invalid\":",
            passed,count,passed==count&&!invalid?"true":"false");
    if(invalid)rqgtest_json_string(out,invalid);else fputs("null",out);
    fputs(",\"samples\":[",out);
    for(size_t i=0;i<count;i++) {
        if(i)fputc(',',out);
        fputs("{\"name\":",out);
        char name[512];
        int nn=snprintf(name,sizeof(name),"%s[%zu]",p->case_id,samples[i].index+1);
        if(nn<0||(size_t)nn>=sizeof(name))return 0;
        rqgtest_json_string(out,name);
        fputs(",\"status\":",out);
        rqgtest_json_string(out,samples[i].status==RQGTEST_PASS?"PASS":
                               samples[i].status==RQGTEST_FAIL?"FAIL":"INVALID");
        fputs(",\"detail\":",out);rqgtest_json_string(out,samples[i].detail);
        fputc('}',out);
    }
    fputs("],\"case_sha256\":{",out);
    rqgtest_json_string(out,p->source_file);fputc(':',out);rqgtest_json_string(out,source);
    fputc(',',out);rqgtest_json_string(out,p->executable_file);
    fputc(':',out);rqgtest_json_string(out,executable);
    fputs("}}\n",out);
    return !ferror(out);

}
#ifdef __cplusplus
}
#endif
#endif
